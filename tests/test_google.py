from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_provider import FakeProvider
from google import Google, plain_notes
import model
from test_fake_provider import google
from test_transport import Access
from transport import ProviderError, Transport

MARCH = model.month_range("2026-03")
SOMEONE = {"email": "jonas@example.com", "displayName": "Jonas Keller"}


class GoogleTest(unittest.TestCase):
    def setUp(self):
        self.fake = self.enterContext(FakeProvider())
        self.fake.add_calendar("google", "home/1", "Home", main=True)
        self.client = Google(Transport(self.fake.google, Access("marker-token-1")))
        self.addCleanup(lambda: self.assertEqual(self.fake.writes, []))

    def add(self, *arguments, **more):
        return self.fake.add_event("google", "home/1", google(*arguments, **more))

    def only(self, *arguments, **more):
        """The one event of a new calendar."""
        self.fake.add_calendar("google", "home/1", "Home")
        self.add(*arguments, **more)
        event, = self.client.events("home/1", *MARCH)
        return event

    def test_calendars_on_several_pages(self):
        self.fake.add_calendar("google", "club", "Club", writable=False)
        self.fake.add_calendar("google", "extra", "Extra")
        self.fake.page_size = 1
        self.assertEqual(self.client.calendars(), [
            {"provider_calendar_id": "home/1", "name": "Home", "writable": True, "main": True},
            {"provider_calendar_id": "club", "name": "Club", "writable": False, "main": False},
            {"provider_calendar_id": "extra", "name": "Extra", "writable": True, "main": False}])

    def test_every_field(self):
        event_id = self.add(location="Bern", description="Bring cake", htmlLink="https://calendar.example.com/1")
        self.assertEqual(self.client.events("home/1", *MARCH), [{
            "provider_event_id": event_id, "version": '"1"', "all_day": False, "starts": "2026-03-10T11:00:00Z",
            "ends": "2026-03-10T12:00:00Z", "zone": "Europe/Zurich", "title": "Lunch", "location": "Bern",
            "notes": "Bring cake", "notes_formatted": False, "series_id": None, "view_only": None, "notes_view_only": None,
            "guests": 0, "organizer": None, "link": "https://calendar.example.com/1", "create_id": event_id, "reminders": []}])

    def test_pages_and_a_page_that_fails(self):
        for day in range(10, 15):
            self.add(start=f"2026-03-{day}", end=f"2026-03-{day + 1}")
        self.fake.page_size = 2
        self.assertEqual([each["starts"][-2:] for each in self.client.events("home/1", *MARCH)], ["10", "11", "12", "13", "14"])
        self.fake.fault()
        self.fake.fault(status=400)
        with self.assertRaises(ProviderError):
            self.client.events("home/1", *MARCH)

    def test_an_answer_of_another_kind_is_refused(self):
        self.add()
        for reply in ({}, {"items": []}, {"kind": "calendar#event", "items": []}):
            for read in (self.client.calendars, lambda: self.client.events("home/1", *MARCH)):
                with self.subTest(reply=reply), self.assertRaises(ProviderError):
                    self.fake.fault(reply=reply)
                    read()
        # Google may leave out an empty list.
        self.fake.fault(reply={"kind": "calendar#events"})
        self.assertEqual(self.client.events("home/1", *MARCH), [])

    def test_all_day_dates(self):
        event = self.only(start="2026-03-10", end="2026-03-12")
        self.assertEqual((event["all_day"], event["starts"], event["ends"], event["zone"]), (True, "2026-03-10", "2026-03-12", None))

    def test_who_may_change_an_event(self):
        me = {"email": "me@example.com", "self": True}
        for more, reason, organizer in (
                ({}, None, None), ({"organizer": SOMEONE}, "other_organizer", "Jonas Keller"),
                ({"organizer": {"email": "jonas@example.com"}}, "other_organizer", "jonas@example.com"),
                ({"organizer": SOMEONE, "guestsCanModify": True}, "other_organizer", "Jonas Keller"),
                ({"organizer": me, "locked": True}, "locked", None), ({"eventType": "focusTime"}, "special_type", None),
                ({"eventType": "birthday"}, "special_type", None)):
            with self.subTest(**more):
                event = self.only(**more)
                self.assertEqual((event["view_only"], event["organizer"]), (reason, organizer))

    def test_guests_are_people_who_get_told(self):
        me, room = {"email": "me@example.com", "self": True, "organizer": True}, {"email": "room@example.com", "resource": True}
        lea = {"email": "lea@example.com"}
        self.assertEqual(self.only(attendees=[me, room, lea])["guests"], 1)
        self.assertEqual(self.only(attendees=[{**me, "organizer": False}, room])["guests"], 0)
        self.assertEqual(self.only(attendeesOmitted=True)["guests"], 1)
        self.assertEqual(self.only(organizer=SOMEONE, attendees=[{**SOMEONE, "organizer": True}, lea, {"self": True}])["guests"], 2)

    def test_notes(self):
        for text, shown in (("a < b & c\r\nnext", ("a < b & c\nnext", False)), ("Tom &amp; Lea", ("Tom & Lea", False)),
                            ("https://example.com/?a=1&copy=2", ("https://example.com/?a=1&copy=2", False)),
                            ("Bring the <b>photos</b>", ("Bring the photos", True)),
                            ("<p>One</p><p>Two<br>Three &lt;3</p>", ("One\nTwo\nThree <3", True)),
                            ('<a href="https://example.com/x">Join</a>', ("Join (https://example.com/x)", True)),
                            ('<a href="https://example.com/x">https://example.com/x</a>', ("https://example.com/x", True))):
            with self.subTest(text=text):
                self.assertEqual(plain_notes(text), shown)

    def test_reminders(self):
        popup, mail = (lambda minutes, method=method: {"method": method, "minutes": minutes} for method in ("popup", "email"))
        for defaults, reminders, expected in (
                ([popup(30), mail(60), popup(10)], {"useDefault": True}, [10, 30]),
                ([mail(60)], {"useDefault": True}, []), ([], {"useDefault": True}, []),
                ([popup(30)], {"useDefault": False, "overrides": [popup(5), popup(0), popup(5), mail(1)]}, [0, 5]),
                ([popup(30)], {"useDefault": False, "overrides": [mail(60)]}, []), ([popup(30)], {"useDefault": False}, [])):
            with self.subTest(defaults=defaults, reminders=reminders):
                self.fake.add_calendar("google", "home/1", "Home", default_reminders=defaults)
                event_id = self.add(reminders=reminders)
                self.assertEqual([each["reminders"] for each in self.client.events("home/1", *MARCH)], [expected])
                # One event comes without the calendar's defaults, so it cannot say them.
                self.assertEqual(self.client.event("home/1", event_id)["reminders"], None if reminders["useDefault"] else expected)

    def test_default_reminders_reach_every_page(self):
        self.fake.add_calendar("google", "home/1", "Home", default_reminders=[{"method": "popup", "minutes": 10}])
        for _ in range(3):
            self.add()
        self.fake.page_size = 1
        self.assertEqual([each["reminders"] for each in self.client.events("home/1", *MARCH)], [[10]] * 3)

    def test_only_safe_links(self):
        self.assertIsNone(self.only(htmlLink="http://calendar.example.com/1")["link"])

    def test_a_new_york_series_across_both_clock_changes(self):
        series = self.add("Call", "2026-03-04T09:00:00-05:00", "2026-03-04T09:30:00-05:00", recurrence=["RRULE:FREQ=WEEKLY"])
        self.fake.providers["google"].calendars["home/1"]["events"][series].data["start"]["timeZone"] = "America/New_York"
        self.fake.providers["google"].calendars["home/1"]["events"][series].data["end"]["timeZone"] = "America/New_York"
        events = self.client.events("home/1", *MARCH)
        # New York changes its clocks on March 8 and Zurich on March 29.
        self.assertEqual([model.local_times(each, "Europe/Zurich")["start_time"] for each in events],
                         ["15:00", "14:00", "14:00", "14:00", "15:00"])
        self.assertEqual({(each["zone"], each["series_id"], each["create_id"]) for each in events},
                         {("America/New_York", series, series)})
        whole = self.client.series("home/1", series)
        self.assertEqual((whole["provider_event_id"], whole["series_id"], whole["starts"], whole["zone"]),
                         (series, None, "2026-03-04T14:00:00Z", "America/New_York"))

    def test_cancelled_events_are_deleted(self):
        event_id = self.add()
        self.assertEqual(self.client.event("home/1", event_id)["title"], "Lunch")
        self.fake.change_event("google", "home/1", event_id, None)
        self.assertIsNone(self.client.event("home/1", event_id))
        self.assertEqual(self.client.events("home/1", *MARCH), [])
        self.add("Off", status="cancelled")
        self.assertEqual(self.client.events("home/1", *MARCH), [])

    def test_an_unknown_answer_is_an_error_without_its_text(self):
        self.add("Secret dinner")
        self.fake.providers["google"].show = lambda *_: {"summary": "Secret dinner"}
        with self.assertRaises(ProviderError) as caught:
            self.client.events("home/1", *MARCH)
        self.assertEqual(str(caught.exception), "provider_error 200")


class WriteTest(unittest.TestCase):
    """The requests that change something, and what the provider made of them."""

    ZONE = "Europe/Zurich"

    def setUp(self):
        self.fake = self.enterContext(FakeProvider())
        self.fake.add_calendar("google", "home/1", "Home", main=True)
        self.client = Google(Transport(self.fake.google, Access("marker-token-1")))

    @staticmethod
    def wanted(**changes):
        return {"title": "Hike", "location": "Rigi", "notes": "Bring water", "all_day": False, "starts": "2026-03-10T11:00:00Z",
                "ends": "2026-03-10T12:00:00Z", "zone": "Europe/Zurich", "repeat": None, "reminders": None, **changes}

    def change(self, event_id, guests=0, **wanted):
        """Send a change of the current version. Return the event and the body."""
        version = self.client.event("home/1", event_id)["version"]
        event = self.client.update("home/1", event_id, version, wanted, guests, False)
        return event, self.fake.writes[-1]["body"]

    def test_create(self):
        event = self.client.create("home/1", "a" * 32, self.wanted())
        write, = self.fake.writes
        self.assertEqual((write["method"], write["path"], write["query"]), ("POST", "/calendar/v3/calendars/home/1/events", {"sendUpdates": "none"}))
        self.assertEqual(write["body"], {
            "id": "a" * 32, "summary": "Hike", "location": "Rigi", "description": "Bring water",
            "start": {"date": None, "dateTime": "2026-03-10T12:00:00+01:00", "timeZone": self.ZONE},
            "end": {"date": None, "dateTime": "2026-03-10T13:00:00+01:00", "timeZone": self.ZONE},
            "reminders": {"useDefault": True, "overrides": None}})
        self.assertEqual((event["provider_event_id"], event["starts"], event["zone"]), ("a" * 32, "2026-03-10T11:00:00Z", self.ZONE))

    def test_repeat_rules_end_with_the_last_day(self):
        allday = {"all_day": True, "starts": "2026-03-10", "ends": "2026-03-11", "zone": None}
        for more, repeat, rule in (
                ({}, {"every": "day", "until": None}, "RRULE:FREQ=DAILY"),
                # Summer time has begun by then, so the day ends two hours before midnight in UTC.
                ({}, {"every": "week", "until": "2026-04-07"}, "RRULE:FREQ=WEEKLY;UNTIL=20260407T215959Z"),
                ({}, {"every": "month", "until": "2026-12-10"}, "RRULE:FREQ=MONTHLY;UNTIL=20261210T225959Z"),
                (allday, {"every": "year", "until": "2030-03-10"}, "RRULE:FREQ=YEARLY;UNTIL=20300310")):
            with self.subTest(rule=rule):
                self.client.create("home/1", f"{len(self.fake.writes):032x}", self.wanted(repeat=repeat, **more))
                self.assertEqual(self.fake.writes[-1]["body"]["recurrence"], [rule])

    def test_both_instants_of_the_hour_that_repeats(self):
        for number, starts in enumerate(("2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z")):
            event = self.client.create("home/1", f"{number:032x}", self.wanted(starts=starts, ends="2026-10-25T03:00:00Z"))
            self.assertEqual(event["starts"], starts)

    def test_between_timed_and_all_day(self):
        event_id = self.fake.add_event("google", "home/1", google("Lunch"))
        event, _ = self.change(event_id, all_day=True, starts="2026-03-10", ends="2026-03-12", zone=None)
        self.assertEqual((event["all_day"], event["starts"], event["ends"]), (True, "2026-03-10", "2026-03-12"))
        event, _ = self.change(event_id, all_day=False, starts="2026-03-10T11:00:00Z", ends="2026-03-10T12:00:00Z", zone=self.ZONE)
        self.assertEqual((event["all_day"], event["starts"]), (False, "2026-03-10T11:00:00Z"))

    def test_notes_come_back_as_they_were_typed(self):
        event_id = self.fake.add_event("google", "home/1", google("Lunch"))
        for notes in ("Cake\n\nCoffee", "3 < 4 & 5 > 2", "<b>not bold</b>", "Tom &amp; Tim", "a <b", ""):
            with self.subTest(notes=notes):
                self.assertEqual(self.change(event_id, notes=notes)[0]["notes"], notes)

    def test_version_and_guests(self):
        event_id = self.fake.add_event("google", "home/1", google("Lunch", attendees=[SOMEONE]))
        with self.assertRaises(ProviderError) as caught:
            self.client.update("home/1", event_id, '"0"', {"title": "Brunch"}, 1, False)
        self.assertEqual((caught.exception.code, caught.exception.status), ("refused", 412))
        with self.assertRaises(ProviderError):
            self.client.delete("home/1", event_id, '"0"', 1)
        for wanted, expected in (({"title": "Brunch"}, "all"), ({"reminders": [5]}, "none"), ({"title": "Tea", "reminders": [6]}, "all")):
            self.change(event_id, guests=1, **wanted)
            self.assertEqual(self.fake.writes[-1]["query"], {"sendUpdates": expected})
        self.client.delete("home/1", event_id, self.client.event("home/1", event_id)["version"], 1)
        self.assertEqual((self.fake.writes[-1]["query"], self.client.event("home/1", event_id)), ({"sendUpdates": "all"}, None))

    def test_what_became_of_a_create(self):
        self.assertIsNone(self.client.created("home/1", "a" * 32, self.wanted()))
        self.client.create("home/1", "a" * 32, self.wanted())
        self.assertEqual(self.client.created("home/1", "a" * 32, self.wanted())["title"], "Hike")
        self.fake.change_event("google", "home/1", "a" * 32, None)
        with self.assertRaises(ProviderError) as caught:
            self.client.created("home/1", "a" * 32, self.wanted())
        self.assertEqual(caught.exception.code, "deleted")
        self.fake.remove_calendar("google", "home/1")
        with self.assertRaises(ProviderError) as caught:
            self.client.created("home/1", "b" * 32, self.wanted())
        self.assertEqual(caught.exception.code, "no_access")


if __name__ == "__main__":
    unittest.main()
