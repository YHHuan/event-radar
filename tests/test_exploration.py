import unittest
from datetime import date, datetime

from event_radar.recommendations import select


def event(key, lens="film", score=80, **extra):
    return {"id": key, "title": key, "organizer": key, "url": "https://example.org/" + key,
            "score": score, "firstStart": "2026-12-11", "lenses": [{"key": lens, "label": lens}],
            "performances": [{"start": "2026-12-11", "end": ""}], **extra}


class ExplorationTests(unittest.TestCase):
    def plan(self, rows, **kw):
        return select(rows, today=date(2026, 12, 10), now=datetime(2026, 12, 10, 15), near_n=1, **kw)

    def test_adds_one_different_direction_without_displacing_urgent_or_near(self):
        urgent = event("deadline", "music", 65, firstStart="2027-03-20",
                       performances=[{"start": "2027-03-20"}], booking={
                           "checked_on": "2026-12-10", "sale_start": "2026-12-11T12:00:00+08:00"})
        result = self.plan([event("main"), event("same"), event("new", "nature", 65), urgent])
        self.assertEqual([r["id"] for r in result["near"]], ["main"])
        self.assertEqual([r["id"] for r in result["advance"]], ["deadline"])
        self.assertEqual([r["id"] for r in result["explore"]], ["new"])
        self.assertIn("意外的興趣", result["explore"][0]["explorationReason"])

    def test_never_fills_slot_with_hidden_closed_low_quality_or_same_organizer(self):
        rows = [event("main"), event("hidden", "nature", 65), event("low", "nature", 20),
                event("same-org", "nature", 65, organizer="main"),
                event("closed", "nature", 65, booking={"status": "closed"}),
                event("cutoff", "nature", 65, booking={"checked_on": "2026-10-01",
                        "registration_end": "2026-12-10T12:00:00+08:00"}),
                event("sold", "nature", 65, registrationNote="已售完"),
                event("old", "nature", 65, performances=[{"start": "2026-11-01"}])]
        self.assertEqual(self.plan(rows, hidden={"hidden"})["explore"], [])

    def test_exploration_does_not_just_repeat_an_explicit_interest(self):
        result = self.plan([event("nature-main", score=99), event("nature", "nature", 65)], interests=["nature"])
        self.assertEqual(result["explore"], [])

    def test_secondary_keyword_is_not_a_new_direction(self):
        concert = event("violin", "music", 65, lenses=[{"key": "music"}, {"key": "film"}])
        result = self.plan([event("main", "music"), concert])
        self.assertEqual(result["explore"], [])

    def test_topic_tag_is_not_asserted_as_the_verified_event_form(self):
        exhibit = event("水下文物展", "theatre_dance", 65,
                        lenses=[{"key": "theatre_dance", "label": "劇場舞蹈"}, {"key": "exhibition"}])
        result = self.plan([event("main"), exhibit])["explore"][0]
        self.assertEqual(result["title"], "水下文物展")
        self.assertNotIn("劇場舞蹈", result["explorationReason"])


if __name__ == "__main__":
    unittest.main()
