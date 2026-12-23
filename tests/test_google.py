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


if __name__ == "__main__":
    unittest.main()
