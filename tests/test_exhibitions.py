from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from event_radar import db, site
from event_radar.dedupe import dedupe_key, perf_key
from event_radar.exhibitions import descriptor


def exhibition(start="2026-09-01T09:00:00", end="2028-12-31T17:00:00", **changes):
    event = {
        "title": "科博館《古代人說故事》南屯山仔腳遺址出土的鐵刀首亮相!",
        "organizer": "國立自然科學博物館", "category": "6", "city": "台中市",
        "source_name": "文化部iCulture", "source_url": "https://example.com/museum/price",
        "ticket_url": "https://example.com/museum/price", "uid": "nmns-exhibition-2018",
        "description_clean": "常設展覽與多媒體互動，認識古代人的生活方式。",
        "base_score": 60, "rule_decision": "keep", "tags": [],
        "performances": [{"start_time": start, "end_time": end, "venue_name": "人類文化廳二樓",
                          "city": "台中市", "venue_address": "台中市館前路1號", "price_text": "100元"}],
    }
    event.update(changes)
    event["dedupe_key"] = dedupe_key(event["title"], start, event["city"], len(event["performances"]))
    for perf in event["performances"]:
        perf["perf_key"] = perf_key(perf["start_time"], perf["venue_name"])
    return event


class ExhibitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for name, value in (("DATA_DIR", root), ("DB_PATH", root / "events.db")):
            patcher = patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.init_db()

    def insert(self, event, *, legacy=False, stamp="2026-09-01T10:00:00+08:00"):
        with db.connect() as conn, patch.object(db, "now_iso", return_value=stamp):
            if legacy:
                # Reproduce the old pipeline's date-based identity and lack of UID.
                event = copy.deepcopy(event)
                event.pop("uid", None)
                with patch("event_radar.exhibitions.prepare_upsert", return_value=False):
                    return db.upsert_event(conn, event)
            return db.upsert_event(conn, copy.deepcopy(event))

    def test_repeated_refresh_has_one_stable_card_and_latest_literal_range(self):
        first = exhibition()
        event_id = self.insert(first)
        with db.connect() as conn:
            key = conn.execute("SELECT dedupe_key FROM events").fetchone()[0]
        for start in ("2026-09-02T09:00:00", "2026-12-08T09:00:00"):
            db.init_db()
            self.assertEqual(self.insert(exhibition(start)), event_id)
        # A shorter announced end must not keep the old 2028 availability.
        self.insert(exhibition("2026-12-08T09:00:00", "2026-12-31T17:00:00"))
        db.init_db()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
            row = conn.execute("SELECT * FROM events").fetchone()
            self.assertEqual(row["dedupe_key"], key)
            self.assertEqual(row["source_uid"], "nmns-exhibition-2018")
            self.assertEqual(row["n_performances"], 1)
            self.assertEqual(row["first_start"], "2026-12-08T09:00:00")
            perfs = conn.execute("SELECT * FROM performances").fetchall()
            self.assertEqual(len(perfs), 1)
            self.assertEqual(perfs[0]["end_time"], "2026-12-31T17:00:00")

    def test_legacy_merge_preserves_feedback_inbox_sources_and_public_aliases(self):
        a, b = exhibition(), exhibition("2026-09-02T09:00:00")
        winner = self.insert(a, legacy=True)
        loser = self.insert(b, legacy=True, stamp="2026-09-02T10:00:00+08:00")
        with db.connect() as conn:
            conn.execute("INSERT INTO feedback(event_id,action,note) VALUES (?, 'want', 'private note')", (loser,))
            conn.execute("INSERT INTO inbox(event_id,url) VALUES (?, 'https://example.com/private')", (loser,))
            conn.execute("UPDATE events SET personal_match_score=92,why_recommended='private preference' WHERE event_id=?", (loser,))
            conn.execute("INSERT INTO event_sources(event_id,source_name,source_url) VALUES (?,'other','https://example.com/other')", (loser,))
        db.init_db()
        db.init_db()
        with db.connect() as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            row = conn.execute("SELECT * FROM events").fetchone()
            self.assertEqual(row["event_id"], winner)
            self.assertEqual(row["dedupe_key"], a["dedupe_key"])
            self.assertEqual(row["personal_match_score"], 92)
            self.assertEqual(conn.execute("SELECT event_id FROM feedback").fetchone()[0], winner)
            self.assertEqual(conn.execute("SELECT event_id FROM inbox").fetchone()[0], winner)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM event_sources").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT alias_key FROM event_aliases").fetchone()[0], b["dedupe_key"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM performances").fetchone()[0], 1)
        self.assertEqual(self.insert(exhibition("2026-12-08T09:00:00")), winner)
        with patch.object(site, "selected_events", return_value=[]), \
             patch.object(site, "cached_events", return_value=[]), \
             patch.object(site, "public_sources", return_value=[]), \
             patch.object(site, "public_watchlist", return_value=[]):
            data = site.snapshot(today=date(2026, 12, 7), max_events=1)
        self.assertEqual(len(data["events"]), 1)
        card = data["events"][0]
        self.assertEqual(card["aliases"], [b["dedupe_key"]])
        self.assertTrue(card["sharedSourceUrl"])
        self.assertEqual(card["performanceCount"], 1)
        self.assertNotIn("private note", str(data))
        self.assertNotIn("private preference", str(data))

    def test_different_venues_editions_titles_and_uids_stay_separate(self):
        base = exhibition(end="2026-10-01T09:00:00")
        self.insert(base)
        other_place = copy.deepcopy(base)
        other_place["performances"][0]["venue_name"] = "人類文化廳一樓"
        self.insert(other_place)
        self.insert(exhibition("2026-10-01T09:00:00", "2026-11-01T09:00:00"))
        self.insert(exhibition(end="2026-10-01T09:00:00", uid="different-official-uid"))
        self.insert(exhibition(end="2026-10-01T09:00:00", title="另一個常設展", uid="other-exhibition"))
        db.init_db()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 5)

    def test_discrete_sessions_and_same_named_workshops_do_not_become_a_range(self):
        for day in ("2026-12-08", "2026-12-15"):
            self.insert(exhibition(day+"T09:00:00", day+"T11:00:00", category="19", uid="recurring-workshop"))
        series = exhibition("2026-12-10T09:00:00", "2026-12-10T10:00:00", title="多場展覽導覽")
        series["performances"].append({**series["performances"][0], "start_time": "2026-12-12T09:00:00",
                                       "end_time": "2026-12-12T10:00:00", "perf_key": "second"})
        series["dedupe_key"] = dedupe_key(series["title"], "2026-12-10", series["city"], 2)
        self.assertIsNone(descriptor(series))
        self.insert(series)
        db.init_db()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 3)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM performances").fetchone()[0], 4)

    def test_legacy_merge_requires_description_and_overlapping_ranges(self):
        self.insert(exhibition(end="2026-10-01T09:00:00"), legacy=True)
        self.insert(exhibition("2026-11-01T09:00:00", "2026-12-01T09:00:00"), legacy=True)
        self.insert(exhibition("2026-09-03T09:00:00", description_clean="different exhibit description"), legacy=True)
        self.insert(exhibition("2026-09-04T09:00:00", description_clean=""), legacy=True)
        db.init_db()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 4)

    def test_existing_pre_uid_schema_upgrades_without_rekeying_other_events(self):
        event_id = self.insert(exhibition("2026-12-08T09:00:00", "2026-12-08T11:00:00", category="7"), legacy=True)
        with db.connect() as conn:
            key = conn.execute("SELECT dedupe_key FROM events").fetchone()[0]
            conn.execute("DROP INDEX idx_event_source_uid")
            conn.execute("ALTER TABLE events DROP COLUMN source_uid")
        db.init_db()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT event_id,dedupe_key FROM events").fetchone()[:], (event_id, key))
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_failed_migration_rolls_back_relationship_changes(self):
        import sqlite3
        a, b = exhibition(), exhibition("2026-09-02T09:00:00")
        winner, loser = self.insert(a, legacy=True), self.insert(b, legacy=True)
        unrelated = self.insert(exhibition(title="獨立講座", category="7"), legacy=True)
        with db.connect() as conn:
            conn.execute("INSERT INTO feedback(event_id,action) VALUES (?,'want')", (loser,))
            conn.execute("INSERT INTO event_aliases(alias_key,event_id) VALUES (?,?)", (b["dedupe_key"], unrelated))
        with self.assertRaises(sqlite3.IntegrityError):
            db.init_db()
        with db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 3)
            self.assertEqual(conn.execute("SELECT event_id FROM feedback").fetchone()[0], loser)
            self.assertEqual(conn.execute("SELECT event_id FROM event_aliases").fetchone()[0], unrelated)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
