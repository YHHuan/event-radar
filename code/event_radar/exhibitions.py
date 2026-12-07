"""Stable identities for iCulture exhibitions with a rolling availability range.

Keep actual sessions and separate editions intact. Legacy rows can only join
when their title, organizer, venue, description and overlapping range agree.
The newest source range wins; old start dates are not invented opening dates.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from .dedupe import normalize_city, perf_key

SOURCE = "文化部iCulture"
TAIPEI = timezone(timedelta(hours=8))
PERFORMANCE_FIELDS = (
    "perf_key", "start_time", "end_time", "venue_name", "venue_address",
    "latitude", "longitude", "city", "price_text", "is_ticketed", "availability_text",
)


def _text(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).replace("臺", "台").casefold()


def _time(value):
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=TAIPEI) if parsed.tzinfo is None else parsed.astimezone(TAIPEI)


def descriptor(event):
    if event.get("source_name") != SOURCE or str(event.get("category")) != "6":
        return None
    perfs = event.get("performances") or []
    if len(perfs) != 1:
        return None
    perf = perfs[0]
    try:
        start = _time(perf["start_time"])
        end = _time(perf["end_time"])
    except (KeyError, TypeError, ValueError):
        return None
    if (end - start).days < 2:
        return None
    title, venue = _text(event.get("title")), _text(perf.get("venue_name"))
    city = normalize_city(perf.get("city") or event.get("city"))
    if not title or not venue or not city:
        return None
    return {
        "key": (title, city, venue, _text(event.get("organizer")), _text(event.get("description_clean"))),
        "place": (city, venue), "start": start, "end": end,
        "uid": str(event.get("source_uid") or event.get("uid") or ""),
    }


def _overlaps(left, right):
    return left["start"] < right["end"] and right["start"] < left["end"]


def _events(conn, extra="", params=()):
    rows = conn.execute(
        "SELECT * FROM events WHERE source_name=? AND category='6' " + extra,
        (SOURCE, *params),
    ).fetchall()
    events = []
    for row in rows:
        event = dict(row)
        event["performances"] = [dict(p) for p in conn.execute(
            "SELECT * FROM performances WHERE event_id=?", (row["event_id"],))]
        if descriptor(event):
            events.append(event)
    return events


def stable_ids(conn):
    return {event["event_id"] for event in _events(conn)}


def _stamp(event):
    try:
        return datetime.fromisoformat(event.get("last_seen_at") or "").timestamp()
    except (TypeError, ValueError):
        return 0


def _replace_performance(conn, event_id, perf):
    # Only called for a verified single continuous range, never discrete shows.
    conn.execute("DELETE FROM performances WHERE event_id=?", (event_id,))
    values = dict(perf, perf_key=perf_key(perf.get("start_time"), perf.get("venue_name")))
    conn.execute(
        f"INSERT INTO performances (event_id,{','.join(PERFORMANCE_FIELDS)}) "
        f"VALUES ({','.join('?' for _ in range(len(PERFORMANCE_FIELDS) + 1))})",
        (event_id, *(values.get(key) for key in PERFORMANCE_FIELDS)),
    )
    conn.execute("UPDATE events SET first_start=?,last_start=?,n_performances=1 WHERE event_id=?",
                 (perf["start_time"], perf["start_time"], event_id))


def _merge(conn, members):
    winner = min(members, key=lambda e: e["event_id"])
    latest = max(members, key=lambda e: (_stamp(e), e["event_id"]))
    wid = winner["event_id"]
    for other in members:
        lid = other["event_id"]
        if lid == wid:
            continue
        conn.execute("UPDATE event_aliases SET event_id=? WHERE event_id=?", (wid, lid))
        conn.execute("INSERT INTO event_aliases(alias_key,event_id) VALUES (?,?)",
                     (other["dedupe_key"], wid))
        conn.execute("UPDATE OR IGNORE event_sources SET event_id=? WHERE event_id=?", (wid, lid))
        conn.execute("UPDATE feedback SET event_id=? WHERE event_id=?", (wid, lid))
        conn.execute("UPDATE inbox SET event_id=? WHERE event_id=?", (wid, lid))
        for field in ("personal_match_score", "noise_score", "is_recommended", "why_recommended",
                      "score_model", "scored_at"):
            if winner.get(field) is None and other.get(field) is not None:
                conn.execute(f"UPDATE events SET {field}=? WHERE event_id=?", (other[field], wid))
                winner[field] = other[field]
        conn.execute("DELETE FROM events WHERE event_id=?", (lid,))
    fields = ("title", "organizer", "description_clean", "source_url", "ticket_url", "image_url",
              "last_seen_at", "status", "base_score", "noise_flags", "rule_decision")
    conn.execute("UPDATE events SET " + ",".join(f"{key}=?" for key in fields) + " WHERE event_id=?",
                 (*(latest.get(key) for key in fields), wid))
    uid = next((e["source_uid"] for e in members if e.get("source_uid")), None)
    conn.execute("UPDATE events SET source_uid=? WHERE event_id=?", (uid, wid))
    _replace_performance(conn, wid, latest["performances"][0])


def merge_legacy(conn):
    """Transactional, idempotent repair, with old public IDs retained as aliases."""
    groups = defaultdict(list)
    for event in _events(conn):
        item = descriptor(event)
        # Missing descriptive evidence cannot establish a legacy duplicate.
        if item["key"][-1] and item["key"][-2]:
            groups[item["key"]].append(event)
    merged = 0
    for events in groups.values():
        clusters = []
        for event in sorted(events, key=lambda e: descriptor(e)["start"]):
            item = descriptor(event)
            cluster = next((group for group in clusters
                            if any(_overlaps(item, descriptor(old)) for old in group)), None)
            if cluster is None:
                clusters.append([event])
            else:
                cluster.append(event)
        for members in clusters:
            uids = {event["source_uid"] for event in members if event.get("source_uid")}
            if len(members) > 1 and len(uids) <= 1:
                _merge(conn, members)
                merged += len(members) - 1
    return merged


def prepare_upsert(conn, event):
    """Resolve a refreshed range before normal upsert; preserve its original ID."""
    item = descriptor(event)
    if not item:
        return False
    existing = _events(conn, "AND (source_uid=? OR title=?)", (item["uid"], event.get("title")))
    matched = []
    for old in existing:
        before = descriptor(old)
        if before["place"] != item["place"] or not _overlaps(before, item):
            continue
        same_uid = item["uid"] and before["uid"] == item["uid"]
        legacy = (not before["uid"] and before["key"] == item["key"] and item["key"][-1])
        if same_uid or legacy:
            matched.append(old)
    if len(matched) == 1:
        event["dedupe_key"] = matched[0]["dedupe_key"]
    else:
        # Initial date separates nonoverlapping editions even if a feed reuses a UID.
        identity = (item["uid"] or item["key"], item["place"], item["start"].date().isoformat())
        event["dedupe_key"] = hashlib.sha1(("exhibition|" + repr(identity)).encode()).hexdigest()[:16]
    return True
