import unittest
from unittest.mock import patch

import requests

from event_radar.collectors import opentix, tixcraft
from event_radar.opentix_listings import consolidate
from event_radar.site import _price


def listing(key, start, end, venue="城市舞台", city="台北市", path="program/123"):
    return dict(id=key, aliases=[], title="演出", source="文化部iCulture", checkedOn="",
                url="https://www.opentix.life/" + path, automatic=False, booking={}, image="",
                city=city, venue=venue, price="", firstStart=start, lastStart=start, lastEnd=end,
                performanceCount=1, performances=[dict(start=start, end=end, venue=venue, city=city,
                                                         address="", price="")])


class ListingTests(unittest.TestCase):
    def test_period_and_individual_shows_reconcile_without_losing_saved_ids(self):
        period = listing("a", "2026-12-25T00:00:00", "2027-01-01T00:00:00", path="event/123?ref=s")
        period.update(source="OPENTIX", aliases=["old"])
        matinee = listing("b", "2026-12-29T14:30:00", "2026-12-29T17:00:00")
        evening = listing("c", "2026-12-29T19:30:00", "2026-12-29T22:00:00")
        result, = consolidate([period, evening, matinee])
        self.assertEqual(result["performanceCount"], 2)
        self.assertEqual(result["aliases"], ["a", "c", "old"])
        self.assertEqual(result["lastEnd"], evening["lastEnd"])

    def test_stale_city_does_not_duplicate_remaining_tour_stop(self):
        show = listing("a", "2027-01-02T16:00:00", "2027-01-02T18:00:00")
        other = dict(show, id="b", city="桃園市")
        second = listing("c", show["firstStart"], show["lastEnd"], "中山堂", "台中市")
        result, = consolidate([other, show, second])
        self.assertEqual({p["city"] for p in result["performances"]}, {"台北市", "台中市"})
        self.assertEqual(result["city"], result["performances"][0]["city"])

    def test_different_programs_unmatched_periods_and_non_ticket_pages_stay_separate(self):
        show = listing("a", "2027-01-02T16:00:00", "2027-01-02T18:00:00")
        later = listing("b", "2027-01-10T00:00:00", "2027-01-12T00:00:00")
        for other in (later, dict(show, id="c", url="https://www.opentix.life/event/234"),
                      dict(show, id="d", url="https://example.com/program/123"),
                      dict(show, id="e", booking={"status": "announced"})):
            self.assertEqual(len(consolidate([show, other])), 2)

    def test_prices_do_not_include_embedded_metadata(self):
        parser = opentix._PageParser()
        parser.feed('<script>{"price":"票價500","image":"bad"}</script><div>票價 300 元</div>')
        self.assertEqual(parser.text, "票價 300 元")
        self.assertEqual(_price('票價500","image":"bad'), "")
        self.assertEqual(_price("票價 300 元"), "票價 300 元")

    @patch.object(tixcraft, "_cfg", return_value={"enabled": True})
    @patch.object(tixcraft.requests, "get")
    def test_tixcraft_blocked_or_unrecognized_listing_is_not_a_successful_empty_fetch(self, get, _cfg):
        get.return_value.raise_for_status.side_effect = requests.HTTPError("403")
        with self.assertRaises(requests.HTTPError):
            tixcraft.collect()
        get.return_value.raise_for_status.side_effect = None
        get.return_value.text = "maintenance"
        with self.assertRaises(ValueError):
            tixcraft.collect()
