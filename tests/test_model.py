import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "quickshell/calendar"))
import model
from model import Invalid

ZURICH = "Europe/Zurich"


def fields(**changes):
    return {"title": "Lunch", "location": "", "notes": "", "all_day": False, "start_date": "2026-03-10",
            "start_time": "12:00", "end_date": "2026-03-10", "end_time": "13:00", "repeat": None,
            "reminders": None, **changes}


def timed(starts, ends, **more):
    return model.event(provider_event_id="e", version="1", all_day=False, starts=starts, ends=ends, **{"zone": ZURICH, **more})


def days(starts, ends):
    return model.event(provider_event_id="e", version="1", all_day=True, starts=starts, ends=ends)


def opened(event, zone=ZURICH):
    """The event as the editor gets it."""
    return {**{name: event[name] for name in model.TEXTS}, **model.local_times(event, zone), "repeat": None,
            **{name: event[name] for name in ("version", "guests", "organizer", "notes_formatted", "view_only", "notes_view_only",
                                             "reminders")}}


class ZoneTest(unittest.TestCase):
    def test_zurich_clock_changes(self):
        read = lambda **changes: model.read_fields(fields(**changes), ZURICH)
        self.assertEqual(read()["starts"], "2026-03-10T11:00:00Z")
        summer = read(start_date="2026-07-01", end_date="2026-07-01")
        self.assertEqual((summer["starts"], summer["ends"]), ("2026-07-01T10:00:00Z", "2026-07-01T11:00:00Z"))
        with self.assertRaises(Invalid) as caught:
            read(start_date="2026-03-29", start_time="02:30", end_date="2026-03-29", end_time="04:00")
        self.assertEqual(caught.exception.field, "start_time")
        with self.assertRaises(Invalid) as caught:
            read(start_date="2026-03-29", start_time="01:00", end_date="2026-03-29", end_time="02:00")
        self.assertEqual(caught.exception.field, "end_time")
        repeated = read(start_date="2026-10-25", start_time="02:30", end_date="2026-10-25", end_time="03:30")
        self.assertEqual((repeated["starts"], repeated["ends"]), ("2026-10-25T00:30:00Z", "2026-10-25T02:30:00Z"))

    def test_windows_zone_names(self):
        self.assertTrue(model.is_zone("Eastern Standard Time"))
        for name in ("Europe/Nowhere", "Customized Time Zone", "tzone://Microsoft/Custom", None):
            self.assertFalse(model.is_zone(name))
        self.assertEqual(model.local_minute("2026-03-10T11:00:00Z", "W. Europe Standard Time"), "2026-03-10T12:00")
        # The name an event came with is the one to send back.
        event = timed("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z", zone="W. Europe Standard Time")
        changed = model.changes(event, opened(event), fields(end_time="14:00"), ZURICH)
        self.assertEqual((changed["zone"], changed["ends"]), ("W. Europe Standard Time", "2026-03-10T13:00:00Z"))

    def test_half_hour_zones(self):
        self.assertEqual(model.read_fields(fields(), "Asia/Kolkata")["starts"], "2026-03-10T06:30:00Z")
        self.assertEqual(model.read_fields(fields(), "Asia/Kathmandu")["starts"], "2026-03-10T06:15:00Z")
        shown = model.local_times(timed("2026-03-10T18:30:00Z", "2026-03-10T19:15:00Z"), "Asia/Kolkata")
        self.assertEqual((shown["start_date"], shown["start_time"], shown["end_time"]), ("2026-03-11", "00:00", "00:45"))

    def test_all_day_dates_never_move(self):
        event = days("2026-03-10", "2026-03-12")
        for zone in ("America/Los_Angeles", "Pacific/Honolulu", "Pacific/Kiritimati", ZURICH):
            with self.subTest(zone=zone):
                shown = model.local_times(event, zone)
                self.assertEqual((shown["start_date"], shown["end_date"], shown["start_time"]), ("2026-03-10", "2026-03-11", None))
                stored = model.read_fields(fields(**shown), zone)
                self.assertEqual((stored["starts"], stored["ends"], stored["zone"]), ("2026-03-10", "2026-03-12", None))
                self.assertTrue(model.overlaps(event, "2026-03-11", "2026-03-12", zone))
                self.assertFalse(model.overlaps(event, "2026-03-12", "2026-03-13", zone))
                self.assertFalse(model.overlaps(event, "2026-03-09", "2026-03-10", zone))

    def test_local_zone_name(self):
        with patch.dict(os.environ, TZ=":Asia/Kolkata"):
            self.assertEqual(model.local_zone(), "Asia/Kolkata")


class RangeTest(unittest.TestCase):
    def test_month_range_has_one_more_day_on_each_side(self):
        self.assertEqual(model.month_range("2026-03"), ("2026-02-28T00:00:00Z", "2026-04-02T00:00:00Z"))
        self.assertEqual(model.month_range("2026-12"), ("2026-11-30T00:00:00Z", "2027-01-02T00:00:00Z"))

    def test_months_between(self):
        self.assertEqual(model.months_between("2026-12-28", "2027-02-01"), ["2026-12", "2027-01"])
        self.assertEqual(model.months_between("2026-01-31", "2026-02-02"), ["2026-01", "2026-02"])

    def test_months_of_an_event(self):
        self.assertEqual(model.months_of(timed("2026-03-15T08:00:00Z", "2026-03-15T09:00:00Z")), ["2026-03"])
        self.assertEqual(model.months_of(timed("2026-03-31T08:00:00Z", "2026-03-31T09:00:00Z")), ["2026-03", "2026-04"])
        self.assertEqual(model.months_of(timed("2026-04-02T00:00:00Z", "2026-04-02T01:00:00Z")), ["2026-04"])
        self.assertEqual(model.months_of(days("2026-01-20", "2026-03-10")), ["2026-01", "2026-02", "2026-03"])

    def test_overlap_uses_the_local_day(self):
        event = timed("2026-03-10T22:30:00Z", "2026-03-10T23:00:00Z")
        self.assertTrue(model.overlaps(event, "2026-03-10", "2026-03-11", ZURICH))
        self.assertFalse(model.overlaps(event, "2026-03-11", "2026-03-12", ZURICH))
        self.assertTrue(model.overlaps(event, "2026-03-11", "2026-03-12", "Asia/Kolkata"))
        moment = timed("2026-03-10T23:00:00Z", "2026-03-10T23:00:00Z")
        self.assertFalse(model.overlaps(moment, "2026-03-10", "2026-03-11", ZURICH))
        self.assertTrue(model.overlaps(moment, "2026-03-11", "2026-03-12", ZURICH))


class EditorTest(unittest.TestCase):
    def test_wrong_values_name_their_field(self):
        for change, field in (({"title": 3}, "title"), ({"notes": "a\0b"}, "notes"), ({"start_date": "2026-02-30"}, "start_date"),
                              ({"start_time": "24:00"}, "start_time"), ({"end_time": None}, "end_time"),
                              ({"end_time": "11:59"}, "end_time"), ({"end_date": "2026-03-09"}, "end_date"),
                              ({"all_day": 1}, "all_day"), ({"repeat": {"every": "hour", "until": None}}, "repeat"),
                              ({"repeat": {"every": "day", "until": "2026-03-09"}}, "repeat"),
                              ({"reminders": 5}, "reminders"), ({"reminders": [True]}, "reminders"), ({"reminders": [-1]}, "reminders"),
                              ({"reminders": [40_321]}, "reminders"), ({"reminders": [1, 2, 3, 4, 5, 6]}, "reminders")):
            with self.subTest(change=change), self.assertRaises(Invalid) as caught:
                model.read_fields(fields(**change), ZURICH)
            self.assertEqual(caught.exception.field, field)
        with self.assertRaises(Invalid):
            model.read_fields({"title": "Lunch"}, ZURICH)

    def test_only_changed_fields_are_wanted(self):
        event = timed("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z", title="Lunch", zone="America/New_York")
        seen = opened(event)
        self.assertEqual(model.changes(event, seen, seen, ZURICH), {})
        self.assertEqual(model.changes(event, seen, {**seen, "title": "Brunch"}, ZURICH), {"title": "Brunch"})
        self.assertEqual(model.changes(event, seen, {**seen, "end_time": "14:00"}, ZURICH),
                         {"all_day": False, "starts": "2026-03-10T11:00:00Z", "ends": "2026-03-10T13:00:00Z",
                          "zone": "America/New_York"})

    def test_reminders_are_checked_only_when_changed(self):
        event = timed("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z", reminders=[-540, 5, 10, 15, 20, 25])
        seen = opened(event)
        self.assertEqual(model.changes(event, seen, {**seen, "title": "Brunch"}, ZURICH), {"title": "Brunch"})
        self.assertEqual(model.changes(event, seen, {**seen, "reminders": [30, 0, 30]}, ZURICH), {"reminders": [0, 30]})
        self.assertEqual(model.changes(event, seen, {**seen, "reminders": None}, ZURICH), {"reminders": None})
        self.assertEqual(model.as_seen({**event, "reminders": [5]}, seen, ZURICH, "1")["reminders"], event["reminders"])

    def test_an_untouched_side_keeps_its_instant_in_the_repeated_hour(self):
        event = timed("2026-10-25T01:30:00Z", "2026-10-25T02:30:00Z")
        seen = opened(event)
        self.assertEqual(seen["start_time"], "02:30")
        changed = model.changes(event, seen, {**seen, "end_time": "04:00"}, ZURICH)
        self.assertEqual((changed["starts"], changed["ends"]), ("2026-10-25T01:30:00Z", "2026-10-25T03:00:00Z"))

    def test_event_across_the_repeated_hour_can_be_edited(self):
        # Half an hour that ends at an earlier wall time than it starts.
        event = timed("2026-10-25T00:45:00Z", "2026-10-25T01:15:00Z")
        seen = opened(event)
        self.assertEqual((seen["start_time"], seen["end_time"]), ("02:45", "02:15"))
        self.assertEqual(model.changes(event, seen, {**seen, "title": "Shift"}, ZURICH), {"title": "Shift"})
        longer = model.changes(event, seen, {**seen, "end_time": "03:30"}, ZURICH)
        self.assertEqual((longer["starts"], longer["ends"]), ("2026-10-25T00:45:00Z", "2026-10-25T02:30:00Z"))
        earlier = model.changes(event, seen, {**seen, "start_time": "01:30"}, ZURICH)
        self.assertEqual((earlier["starts"], earlier["ends"]), ("2026-10-24T23:30:00Z", "2026-10-25T01:15:00Z"))
        rebuilt = model.as_seen({**event, "version": "2"}, seen, ZURICH, "1")
        self.assertEqual((rebuilt["starts"], rebuilt["ends"]), (event["starts"], event["ends"]))

    def test_switching_to_all_day_and_back(self):
        event = timed("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z")
        seen = opened(event)
        changed = model.changes(event, seen, {**seen, "all_day": True, "start_time": None, "end_time": None}, ZURICH)
        self.assertEqual(changed, {"all_day": True, "starts": "2026-03-10", "ends": "2026-03-11", "zone": None})
        event = days("2026-03-10", "2026-03-11")
        seen = opened(event)
        changed = model.changes(event, seen, {**seen, "all_day": False, "start_time": "08:00", "end_time": "09:00"}, ZURICH)
        self.assertEqual(changed, {"all_day": False, "starts": "2026-03-10T07:00:00Z", "ends": "2026-03-10T08:00:00Z",
                                   "zone": ZURICH})

    def test_the_base_is_what_the_user_saw(self):
        old = timed("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z", title="Lunch", guests=2)
        new = {**old, "version": "2", "title": "Lunch with Tim", "starts": "2026-03-10T11:30:00Z", "guests": 5,
               "organizer": "Tim", "notes_formatted": True}
        self.assertEqual(model.as_seen(new, opened(old), ZURICH, "1"), old)
        self.assertEqual(model.as_seen(new, opened(old), ZURICH, "7")["version"], "7")
        with self.assertRaises(Invalid):
            model.as_seen(new, {**opened(old), "guests": None}, ZURICH, "1")

    def test_links(self):
        self.assertEqual(model.safe_link("https://calendar.example.com/a?b=c"), "https://calendar.example.com/a?b=c")
        for link in ("http://example.com", "file:///etc/passwd", "https://a b", "https://a\nb", "https://a\x7f", "https://", None):
            with self.subTest(link=link):
                self.assertIsNone(model.safe_link(link))


class SeriesTest(unittest.TestCase):
    def test_minutes_apply_to_the_series_own_start(self):
        # New York switches three weeks before Zurich, so the clicked date shows another hour.
        series = timed("2026-01-05T14:00:00Z", "2026-01-05T15:00:00Z", zone="America/New_York")
        shown = opened(series)
        self.assertEqual(shown["start_time"], "15:00")
        minutes = model.series_minutes(shown, {**shown, "start_time": "16:30", "end_time": "17:00"})
        self.assertEqual(minutes, (90, 60))
        self.assertEqual(model.shift_series(series["starts"], series["ends"], series["zone"], *minutes),
                         ("2026-01-05T15:30:00Z", "2026-01-05T16:00:00Z"))
        self.assertEqual(model.shift_series("2026-07-06T13:00:00Z", "2026-07-06T14:00:00Z", series["zone"], *minutes),
                         ("2026-07-06T14:30:00Z", "2026-07-06T15:00:00Z"))

    def test_each_side_follows_the_wall_clock_over_a_clock_change(self):
        shift = lambda starts, ends, *minutes: model.shift_series(starts, ends, ZURICH, *minutes)
        # March 29: 01:30 to 03:30 is one hour long. Starting at 03:00 leaves half an hour.
        self.assertEqual(shift("2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", 90, 0),
                         ("2026-03-29T01:00:00Z", "2026-03-29T01:30:00Z"))
        with self.assertRaises(Invalid):
            shift("2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", 60, 0)
        # October 25: 01:30 to 03:30 is three hours long, and one hour later the start is the first 02:30.
        self.assertEqual(shift("2026-10-24T23:30:00Z", "2026-10-25T02:30:00Z", 60, 60),
                         ("2026-10-25T00:30:00Z", "2026-10-25T03:30:00Z"))
        self.assertEqual(shift("2026-10-25T01:30:00Z", "2026-10-25T02:30:00Z", 0, 30),
                         ("2026-10-25T01:30:00Z", "2026-10-25T03:00:00Z"))

    def test_series_changes(self):
        series = timed("2026-01-05T14:00:00Z", "2026-01-05T15:00:00Z", zone="America/New_York", title="Team")
        seen = opened(series)
        self.assertEqual(model.series_changes(series, seen, {**seen, "title": "All", "start_time": "15:30"}, ZURICH),
                         {"title": "All", "all_day": False, "starts": "2026-01-05T14:30:00Z", "ends": "2026-01-05T15:00:00Z",
                          "zone": "America/New_York"})

    def test_midnight_in_the_series_zone_is_the_limit(self):
        shift = lambda minutes: model.shift_series("2026-01-06T03:00:00Z", "2026-01-06T04:00:00Z", "America/New_York",
                                                   minutes, minutes)
        self.assertEqual(shift(119)[0], "2026-01-06T04:59:00Z")
        with self.assertRaises(Invalid):
            shift(120)

    def test_other_dates_and_a_reversed_end_are_refused(self):
        shown = opened(timed("2026-01-05T14:00:00Z", "2026-01-05T15:00:00Z"))
        with self.assertRaises(Invalid) as caught:
            model.series_minutes(shown, {**shown, "start_date": "2026-01-06"})
        self.assertEqual(caught.exception.field, "start_date")
        with self.assertRaises(Invalid):
            model.shift_series("2026-01-05T14:00:00Z", "2026-01-05T15:00:00Z", ZURICH, 0, -61)


if __name__ == "__main__":
    unittest.main()
