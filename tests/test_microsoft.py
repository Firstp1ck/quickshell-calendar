import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_provider import FakeProvider
from microsoft import Microsoft
import model
from test_fake_provider import graph
from test_transport import Access
from transport import ProviderError, Transport

MARCH = model.month_range("2026-03")
WEEKLY = {"pattern": {"type": "weekly", "interval": 1}, "range": {"type": "endDate", "startDate": "2026-03-04", "endDate": "2026-04-01"}}


def person(name, kind="required"):
    return {"type": kind, "emailAddress": {"name": name, "address": f"{name}@example.com"}}


class MicrosoftTest(unittest.TestCase):
    def setUp(self):
        self.fake = self.enterContext(FakeProvider())
        self.fake.add_calendar("ms_graph", "home/1", "Home", main=True)
        self.client = Microsoft(Transport(self.fake.microsoft, Access("marker-token-1")))
        self.addCleanup(lambda: self.assertEqual(self.fake.writes, []))

    def add(self, *arguments, zone=None, **more):
        data = graph(*arguments, **more)
        if zone:
            data["start"]["timeZone"] = data["end"]["timeZone"] = zone
        return self.fake.add_event("ms_graph", "home/1", data)

    def only(self, *arguments, **more):
        """The one event of a new calendar."""
        self.fake.add_calendar("ms_graph", "home/1", "Home")
        self.add(*arguments, **more)
        event, = self.client.events("home/1", *MARCH)
        return event

    def test_calendars_on_several_pages(self):
        self.fake.add_calendar("ms_graph", "club", "Club", writable=False)
        self.fake.page_size = 1
        self.assertEqual(self.client.calendars(), [
            {"provider_calendar_id": "home/1", "name": "Home", "writable": True, "main": True},
            {"provider_calendar_id": "club", "name": "Club", "writable": False, "main": False}])

    def test_every_field(self):
        event_id = self.add(location={"displayName": "Bern"}, body={"contentType": "html", "content": "<p>Bring cake</p>\r\n"},
                            webLink="https://outlook.example.com/1", transactionId="made-here")
        self.assertEqual(self.client.events("home/1", *MARCH), [{
            "provider_event_id": event_id, "version": 'W/"1"', "all_day": False, "starts": "2026-03-10T11:00:00Z",
            "ends": "2026-03-10T12:00:00Z", "zone": "Europe/Zurich", "title": "Lunch", "location": "Bern",
            "notes": "Bring cake", "notes_formatted": True, "series_id": None, "view_only": None, "notes_view_only": None,
            "guests": 0, "organizer": None, "link": "https://outlook.example.com/1", "create_id": "made-here",
            "reminders": []}])

    def test_every_page_has_the_same_form(self):
        for day in range(10, 15):
            self.add(start=f"2026-03-{day}T12:00:00", end=f"2026-03-{day}T13:00:00", body={"contentType": "html", "content": "<b>x</b>"})
        self.fake.page_size = 2
        events = self.client.events("home/1", *MARCH)
        self.assertEqual([each["starts"] for each in events], [f"2026-03-{day}T11:00:00Z" for day in range(10, 15)])
        self.assertEqual({each["notes"] for each in events}, {"x"})
        self.fake.fault()
        self.fake.fault(status=400)
        with self.assertRaises(ProviderError):
            self.client.events("home/1", *MARCH)

    def test_a_paging_link_to_another_host_is_refused(self):
        for day in (10, 11):
            self.add(start=f"2026-03-{day}T12:00:00", end=f"2026-03-{day}T13:00:00")
        self.fake.page_size = 1
        with FakeProvider() as other:
            self.fake.paging_address = other.microsoft
            with self.assertRaises(ProviderError):
                self.client.events("home/1", *MARCH)
            self.assertEqual(other.requests, [])

    def test_all_day_dates_stay(self):
        event = self.only(start="2026-03-10T00:00:00", end="2026-03-12T00:00:00", zone="America/New_York", isAllDay=True)
        self.assertEqual((event["all_day"], event["starts"], event["ends"], event["zone"]), (True, "2026-03-10", "2026-03-12", None))

    def test_who_may_change_what(self):
        jonas = {"emailAddress": {"name": "Jonas Keller", "address": "jonas@example.com"}}
        event = self.only(isOrganizer=False, organizer=jonas, attendees=[person("jonas"), person("me"), person("room", "resource")])
        self.assertEqual((event["view_only"], event["organizer"], event["guests"]), ("other_organizer", "Jonas Keller", 1))
        event = self.only(isOnlineMeeting=True, attendees=[person("me"), person("lea", "optional")])
        self.assertEqual((event["view_only"], event["notes_view_only"], event["guests"]), (None, "online_meeting", 1))

    def test_a_windows_zone_name_is_kept_and_understood(self):
        series = self.add("Call", "2026-03-04T09:00:00", "2026-03-04T09:30:00", zone="Eastern Standard Time", recurrence=WEEKLY,
                          transactionId="made-here")
        events = self.client.events("home/1", *MARCH)
        self.assertEqual([model.local_times(each, "Europe/Zurich")["start_time"] for each in events],
                         ["15:00", "14:00", "14:00", "14:00", "15:00"])
        self.assertEqual({(each["zone"], each["series_id"]) for each in events}, {("Eastern Standard Time", series)})
        whole = self.client.series("home/1", series)
        self.assertEqual((whole["starts"], whole["zone"], whole["series_id"], whole["create_id"]),
                         ("2026-03-04T14:00:00Z", "Eastern Standard Time", None, "made-here"))
        self.assertEqual(self.client.create_id("home/1", series), "made-here")
        moved = model.shift_series(whole["starts"], whole["ends"], whole["zone"], 30, 30)
        self.assertEqual(moved, ("2026-03-04T14:30:00Z", "2026-03-04T15:00:00Z"))

    def test_a_series_in_the_hour_that_repeats_in_autumn_keeps_its_instants(self):
        # 01:30 and the end at 02:00 come after the clocks went back, so both are standard time.
        series = self.add("Call", "2026-11-01T06:30:00", "2026-11-01T07:00:00", zone="UTC", recurrence=WEEKLY,
                          originalStartTimeZone="Eastern Standard Time")
        whole = self.client.series("home/1", series)
        self.assertEqual((whole["starts"], whole["ends"], whole["zone"]),
                         ("2026-11-01T06:30:00Z", "2026-11-01T07:00:00Z", "Eastern Standard Time"))

    def test_a_cancelled_event_counts_as_deleted(self):
        self.add("Kept")
        event_id = self.add("Cancelled", isCancelled=True)
        self.assertEqual([each["title"] for each in self.client.events("home/1", *MARCH)], ["Kept"])
        self.assertIsNone(self.client.event("home/1", event_id))
        self.assertIsNone(self.client.series("home/1", event_id))
        for request in self.fake.requests:
            self.assertIn("isCancelled", request["query"]["$select"].split(","))

    def test_a_custom_zone_is_read_in_utc(self):
        series = self.add(start="2026-03-04T12:00:00", end="2026-03-04T13:00:00", recurrence=WEEKLY,
                          originalStartTimeZone="tzone://Microsoft/Custom")
        whole = self.client.series("home/1", series)
        self.assertEqual((whole["starts"], model.is_zone(whole["zone"])), ("2026-03-04T11:00:00Z", False))
        self.assertEqual(self.only(originalStartTimeZone="tzone://Microsoft/Utc")["zone"], "UTC")

    def test_reminders(self):
        for on, minutes, expected in ((True, 30, [30]), (True, 0, [0]), (False, 30, [])):
            with self.subTest(on=on, minutes=minutes):
                self.assertEqual(self.only(isReminderOn=on, reminderMinutesBeforeStart=minutes)["reminders"], expected)

    def test_a_deleted_event_is_not_found(self):
        event_id = self.add()
        self.assertEqual(self.client.event("home/1", event_id)["title"], "Lunch")
        self.fake.change_event("ms_graph", "home/1", event_id, None)
        with self.assertRaises(ProviderError) as caught:
            self.client.event("home/1", event_id)
        self.assertEqual((caught.exception.code, caught.exception.status), ("no_access", 404))


class WriteTest(unittest.TestCase):
    """The requests that change something, and what the provider made of them."""

    def setUp(self):
        self.enterContext(patch.dict(os.environ, TZ="Europe/Zurich"))
        self.fake = self.enterContext(FakeProvider())
        self.fake.add_calendar("ms_graph", "home/1", "Home", main=True)
        self.client = Microsoft(Transport(self.fake.microsoft, Access("marker-token-1")))

    @staticmethod
    def wanted(**changes):
        return {"title": "Hike", "location": "Rigi", "notes": "Bring water", "all_day": False, "starts": "2026-03-10T11:00:00Z",
                "ends": "2026-03-10T12:00:00Z", "zone": "Europe/Zurich", "repeat": None, "reminders": None, **changes}

    ALL_DAY = {"all_day": True, "starts": "2026-03-10", "ends": "2026-03-11", "zone": None}

    def create(self, **changes):
        event = self.client.create("home/1", f"{len(self.fake.writes):032x}", self.wanted(**changes))
        return event, self.fake.writes[-1]["body"]

    def test_create(self):
        event, body = self.create()
        self.assertEqual(body, {
            "transactionId": "0" * 32, "subject": "Hike", "location": {"displayName": "Rigi"},
            "body": {"contentType": "text", "content": "Bring water"}, "isAllDay": False,
            "start": {"dateTime": "2026-03-10T12:00:00", "timeZone": "Europe/Zurich"},
            "end": {"dateTime": "2026-03-10T13:00:00", "timeZone": "Europe/Zurich"}})
        self.assertEqual((event["create_id"], event["starts"], event["notes"]), ("0" * 32, "2026-03-10T11:00:00Z", "Bring water"))
        event, body = self.create(**self.ALL_DAY)
        self.assertEqual((body["start"]["dateTime"], body["end"]["dateTime"], event["starts"], event["ends"]),
                         ("2026-03-10T00:00:00", "2026-03-11T00:00:00", "2026-03-10", "2026-03-11"))

    def test_repeat_rules(self):
        for more, every, until, pattern, limits in (
                ({}, "day", None, {"type": "daily"}, {"type": "noEnd"}),
                ({}, "week", "2026-04-07", {"type": "weekly", "daysOfWeek": ["tuesday"], "firstDayOfWeek": "monday"},
                 {"type": "endDate", "endDate": "2026-04-07"}),
                (self.ALL_DAY, "month", None, {"type": "absoluteMonthly", "dayOfMonth": 10}, {"type": "noEnd"}),
                (self.ALL_DAY, "year", "2030-03-10", {"type": "absoluteYearly", "dayOfMonth": 10, "month": 3},
                 {"type": "endDate", "endDate": "2030-03-10"})):
            with self.subTest(every=every):
                self.assertEqual(self.create(repeat={"every": every, "until": until}, **more)[1]["recurrence"], {
                    "pattern": {**pattern, "interval": 1},
                    "range": {**limits, "startDate": "2026-03-10", "recurrenceTimeZone": "Europe/Zurich"}})

    def test_the_first_day_of_a_series_is_the_local_one(self):
        body = self.create(starts="2026-03-09T23:30:00Z", ends="2026-03-10T00:30:00Z", repeat={"every": "week", "until": None})[1]
        self.assertEqual((body["recurrence"]["range"]["startDate"], body["recurrence"]["pattern"]["daysOfWeek"]), ("2026-03-10", ["tuesday"]))

    def test_both_instants_of_the_hour_that_repeats(self):
        for starts in ("2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z"):
            self.assertEqual(self.create(starts=starts, ends="2026-10-25T03:00:00Z")[0]["starts"], starts)

    def test_a_windows_zone_name_is_sent_back(self):
        data = graph("Team", "2026-03-04T09:00:00", "2026-03-04T09:30:00", recurrence=WEEKLY)
        data["start"]["timeZone"] = data["end"]["timeZone"] = "W. Europe Standard Time"
        series_id = self.fake.add_event("ms_graph", "home/1", data)
        series = self.client.series("home/1", series_id)
        event = self.client.update("home/1", series_id, series["version"], {
            "all_day": False, "starts": "2026-03-04T08:30:00Z", "ends": "2026-03-04T09:00:00Z", "zone": series["zone"]}, 0, True)
        body = self.fake.writes[-1]["body"]
        self.assertEqual(body, {"isAllDay": False, "start": {"dateTime": "2026-03-04T09:30:00", "timeZone": "W. Europe Standard Time"},
                                "end": {"dateTime": "2026-03-04T10:00:00", "timeZone": "W. Europe Standard Time"}})
        self.assertEqual((event["starts"], event["zone"]), ("2026-03-04T08:30:00Z", "W. Europe Standard Time"))

    def test_a_series_never_moves_into_utc(self):
        with self.assertRaises(ProviderError) as caught:
            self.client.update("home/1", "series", 'W/"1"', {"all_day": False, "starts": "2026-10-25T01:30:00Z",
                                                             "ends": "2026-10-25T02:30:00Z", "zone": "Europe/Zurich"}, 0, True)
        self.assertEqual((caught.exception.code, self.fake.requests), ("refused", []))

    def test_an_outdated_change_is_refused(self):
        event_id = self.fake.add_event("ms_graph", "home/1", graph("Lunch"))
        with self.assertRaises(ProviderError) as caught:
            self.client.update("home/1", event_id, 'W/"0"', {"title": "Brunch"}, 0, False)
        self.assertEqual((caught.exception.status, self.fake.event("ms_graph", "home/1", event_id)["subject"]), (412, "Lunch"))

    def test_what_became_of_a_create(self):
        for more in ({}, self.ALL_DAY, {"starts": "2026-03-10T23:30:00Z", "ends": "2026-03-11T00:30:00Z"}):
            with self.subTest(**more):
                number = f"{len(self.fake.writes):032x}"
                for day in ("09", "10", "11"):
                    self.fake.add_event("ms_graph", "home/1", graph("Other", f"2026-03-{day}T10:00:00", f"2026-03-{day}T11:00:00"))
                self.assertIsNone(self.client.created("home/1", number, self.wanted(**more)))
                self.create(**more)
                self.fake.page_size = 1
                self.assertEqual(self.client.created("home/1", number, self.wanted(**more))["title"], "Hike")
                self.fake.page_size = None


if __name__ == "__main__":
    unittest.main()
