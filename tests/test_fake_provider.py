"""The fake server has to behave like the measurements in section 10 of the v0.1.0 plan."""
from http.client import RemoteDisconnected
import json
from pathlib import Path
import sys
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from fake_provider import FakeProvider

DAY = dict(timeMin="2026-03-01T00:00:00Z", timeMax="2026-04-02T00:00:00Z", singleEvents="true")
VIEW = dict(startDateTime="2026-03-01T00:00:00Z", endDateTime="2026-04-02T00:00:00Z")


def google(title="Lunch", start="2026-03-10T12:00:00+01:00", end="2026-03-10T13:00:00+01:00", **more):
    side = lambda value: {"dateTime": value, "timeZone": "Europe/Zurich"} if "T" in value else {"date": value}
    return {"summary": title, "start": side(start), "end": side(end), **more}


def graph(title="Lunch", start="2026-03-10T12:00:00", end="2026-03-10T13:00:00", **more):
    side = lambda value: {"dateTime": value, "timeZone": "Europe/Zurich"}
    return {"subject": title, "start": side(start), "end": side(end), **more}


class FakeCase(unittest.TestCase):
    def setUp(self):
        self.fake = self.enterContext(FakeProvider())
        for provider in ("google", "ms_graph"):
            self.fake.add_calendar(provider, "home", "Home", main=True)

    def call(self, method, url, body=None, token="marker-token-1", **headers):
        headers = {"Authorization": f"Bearer {token}", **{name.replace("_", "-"): value for name, value in headers.items()}}
        data = None if body is None else json.dumps(body).encode()
        try:
            with urlopen(Request(url, data, headers, method=method), timeout=10) as reply:
                return reply.status, json.loads(reply.read() or b"null")
        except HTTPError as error:
            with error:
                return error.code, json.loads(error.read())


class GoogleTest(FakeCase):
    def setUp(self):
        super().setUp()
        self.events = self.fake.google + "/calendars/home/events"

    def month(self):
        return self.call("GET", f"{self.events}?{urlencode(DAY)}")[1]["items"]

    def test_create_versions_and_delete(self):
        body = {**google(), "id": "abcde12345"}
        status, made = self.call("POST", self.events, body)
        self.assertEqual((status, made["id"]), (200, "abcde12345"))
        self.assertEqual(self.call("POST", self.events, body)[0], 409)
        one = f"{self.events}/abcde12345"
        status, changed = self.call("PATCH", one, {"summary": "Brunch"}, If_Match=made["etag"])
        self.assertEqual((status, changed["summary"], changed["start"]), (200, "Brunch", made["start"]))
        for method, change in (("PATCH", {"summary": "Old"}), ("DELETE", None)):
            self.assertEqual(self.call(method, one, change, If_Match=made["etag"])[0], 412)
        self.assertEqual(self.call("GET", one)[1], changed)
        self.assertEqual(self.call("DELETE", one, If_Match=changed["etag"])[0], 204)
        self.assertEqual(self.call("GET", one)[1]["status"], "cancelled")
        self.assertEqual(self.call("DELETE", one)[0], 410)
        self.assertEqual(self.call("POST", self.events, body)[0], 409)
        self.assertEqual(self.month(), [])
        self.assertEqual([each["method"] for each in self.fake.writes].count("POST"), 3)

    def test_switching_to_all_day_needs_null_for_the_unused_field(self):
        event_id = self.fake.add_event("google", "home", google())
        dates = lambda **more: {"start": {"date": "2026-03-10", **more}, "end": {"date": "2026-03-11", **more}}
        self.assertEqual(self.call("PATCH", f"{self.events}/{event_id}", dates())[0], 400)
        status, changed = self.call("PATCH", f"{self.events}/{event_id}", dates(dateTime=None, timeZone=None))
        self.assertEqual((status, changed["start"]), (200, {"date": "2026-03-10"}))

    def test_series(self):
        series = self.fake.add_event("google", "home", google(
            start="2026-03-16T12:00:00+01:00", end="2026-03-16T13:00:00+01:00", recurrence=["RRULE:FREQ=WEEKLY;UNTIL=20260406T100000Z"]))
        dates = self.month()
        # The last date follows the clock change of March 29; UNTIL includes the date on April 6.
        self.assertEqual([each["start"]["dateTime"] for each in dates],
                         ["2026-03-16T12:00:00+01:00", "2026-03-23T12:00:00+01:00", "2026-03-30T12:00:00+02:00"])
        self.assertEqual({each["recurringEventId"] for each in dates}, {series})
        self.call("PATCH", f"{self.events}/{dates[0]['id']}", {"summary": "Special"}, If_Match=dates[0]["etag"])
        # A date has the version of its series, so changing another date outdates it.
        self.assertEqual(self.call("PATCH", f"{self.events}/{dates[1]['id']}", {"summary": "x"}, If_Match=dates[1]["etag"])[0], 412)
        self.assertEqual(self.call("DELETE", f"{self.events}/{dates[1]['id']}")[0], 204)
        self.assertEqual([each["summary"] for each in self.month()], ["Special", "Lunch"])
        self.call("PATCH", f"{self.events}/{series}", {"location": "Bern"})
        self.assertEqual([each["summary"] for each in self.month()], ["Special", "Lunch"])
        self.call("PATCH", f"{self.events}/{series}", {"summary": "All"})
        self.assertEqual([each["summary"] for each in self.month()], ["All", "All"])
        self.call("PATCH", f"{self.events}/{series}", {"start": {"dateTime": "2026-03-16T12:30:00+01:00"}})
        self.assertEqual(len(self.month()), 3)

    def test_paging_and_calendars(self):
        for day in range(10, 15):
            self.fake.add_event("google", "home", google(start=f"2026-03-{day}", end=f"2026-03-{day + 1}"))
        self.fake.page_size = 2
        found, token = [], None
        for _ in range(3):
            reply = self.call("GET", f"{self.events}?{urlencode({**DAY, **({'pageToken': token} if token else {})})}")[1]
            found += [each["start"]["date"] for each in reply["items"]]
            token = reply.get("nextPageToken")
        self.assertEqual((found, token), ([f"2026-03-{day}" for day in range(10, 15)], None))
        self.fake.add_calendar("google", "club", "Club", writable=False)
        roles = [each["accessRole"] for each in self.call("GET", self.fake.google + "/users/me/calendarList")[1]["items"]]
        self.assertEqual(roles, ["owner", "reader"])
        self.assertEqual(self.call("POST", self.fake.google + "/calendars/club/events", google())[0], 403)
        self.fake.remove_calendar("google", "club")
        self.assertEqual(self.call("GET", self.fake.google + "/calendars/club")[0], 404)


class MicrosoftTest(FakeCase):
    def setUp(self):
        super().setUp()
        self.events = self.fake.microsoft + "/me/calendars/home/events"
        self.view = f"{self.fake.microsoft}/me/calendars/home/calendarView?{urlencode(VIEW)}"

    def test_create_versions_and_delete(self):
        body = graph(transactionId="t1")
        status, made = self.call("POST", self.events, body)
        self.assertEqual(status, 201)
        self.assertEqual(self.call("POST", self.events, body), (201, made))
        one = f"{self.events}/{made['id']}"
        self.assertEqual(self.call("PATCH", one, {"subject": "Brunch"}, If_Match=made["@odata.etag"])[0], 200)
        self.assertEqual(self.call("PATCH", one, {"subject": "Old"}, If_Match=made["@odata.etag"])[0], 412)
        # Measured: an outdated delete still deletes.
        self.assertEqual(self.call("DELETE", one, If_Match=made["@odata.etag"])[0], 204)
        self.assertEqual((self.call("GET", one)[0], self.call("DELETE", one)[0]), (404, 404))
        self.assertNotEqual(self.call("POST", self.events, body)[1]["id"], made["id"])
        self.assertEqual(self.call("GET", f"{self.events}?{urlencode({'$filter': 'transactionId eq 1'})}")[0], 400)

    def test_zones_text_and_all_day(self):
        self.fake.add_event("ms_graph", "home", graph(body={"contentType": "html", "content": "<p>Hello</p>"}))
        self.fake.add_event("ms_graph", "home", graph("Trip", "2026-03-20T00:00:00", "2026-03-21T00:00:00", isAllDay=True))
        plain, day = self.call("GET", self.view, Prefer='outlook.body-content-type="text"')[1]["value"]
        self.assertEqual((plain["start"]["dateTime"], plain["originalStartTimeZone"]), ("2026-03-10T11:00:00.0000000", "Europe/Zurich"))
        self.assertEqual(plain["body"], {"contentType": "text", "content": "Hello"})
        self.assertEqual(day["start"], {"dateTime": "2026-03-20T00:00:00.0000000", "timeZone": "UTC"})
        local = self.call("GET", self.view, Prefer='outlook.timezone="Europe/Zurich"')[1]["value"][0]
        self.assertEqual(local["start"], {"dateTime": "2026-03-10T12:00:00.0000000", "timeZone": "Europe/Zurich"})

    def test_series(self):
        repeat = {"pattern": {"type": "weekly", "interval": 1}, "range": {"type": "endDate", "startDate": "2026-03-16", "endDate": "2026-03-30"}}
        series = self.fake.add_event("ms_graph", "home", graph(start="2026-03-16T12:00:00", end="2026-03-16T13:00:00", recurrence=repeat))
        dates = self.call("GET", self.view)[1]["value"]
        self.assertEqual([each["start"]["dateTime"][:16] for each in dates], ["2026-03-16T11:00", "2026-03-23T11:00", "2026-03-30T10:00"])
        self.assertEqual({each["seriesMasterId"] for each in dates}, {series})
        change = lambda each, body: self.call("PATCH", f"{self.events}/{each}", body)[0]
        self.assertEqual(change(dates[0]["id"], {"subject": "Special"}), 200)
        titles = lambda: [each["subject"] for each in self.call("GET", self.view)[1]["value"]]
        # Each date has its own version, so the second one is still current.
        self.assertEqual(self.call("GET", self.view)[1]["value"][1]["@odata.etag"], dates[1]["@odata.etag"])
        change(series, {"subject": "All"})
        self.assertEqual(titles(), ["Special", "All", "All"])
        self.call("DELETE", f"{self.events}/{dates[1]['id']}")
        self.assertEqual(titles(), ["Special", "All"])
        change(series, graph(start="2026-03-16T12:30:00", end="2026-03-16T13:30:00"))
        self.assertEqual(titles(), ["Lunch", "Lunch", "Lunch"])

    def test_paging_link_stays_on_the_host(self):
        for day in range(10, 13):
            self.fake.add_event("ms_graph", "home", graph(start=f"2026-03-{day}T12:00:00", end=f"2026-03-{day}T13:00:00"))
        self.fake.page_size = 2
        first = self.call("GET", self.view)[1]
        self.assertTrue(first["@odata.nextLink"].startswith(self.fake.microsoft))
        second = self.call("GET", first["@odata.nextLink"])[1]
        self.assertEqual((len(first["value"]), len(second["value"]), "@odata.nextLink" in second), (2, 1, False))


class FaultTest(FakeCase):
    def test_every_disturbance(self):
        events = self.fake.google + "/calendars/home/events"
        self.assertEqual(self.call("GET", events, token="old")[0], 401)
        for status in (401, 403, 404, 409, 410, 412, 429, 503):
            self.fake.fault(status=status, method="POST", path="/events", headers={"Retry-After": "1"})
            self.assertEqual(self.call("POST", events, google())[0], status)
        self.assertEqual(self.fake.providers["google"].calendars["home"]["events"], {})
        self.fake.fault(drop=True, method="POST")
        with self.assertRaises((RemoteDisconnected, ConnectionResetError)):
            self.call("POST", events, {**google(), "id": "abcde"})
        self.assertEqual(self.fake.event("google", "home", "abcde")["summary"], "Lunch")
        self.fake.fault(delay=0.2)
        began = time.monotonic()
        self.call("GET", f"{events}/abcde")
        self.assertGreaterEqual(time.monotonic() - began, 0.2)

    def test_changes_made_elsewhere_are_not_recorded_as_writes(self):
        event_id = self.fake.add_event("ms_graph", "home", graph())
        self.fake.change_event("ms_graph", "home", event_id, {"subject": "Elsewhere"})
        self.assertEqual(self.fake.event("ms_graph", "home", event_id)["subject"], "Elsewhere")
        self.fake.change_event("ms_graph", "home", event_id, None)
        self.assertIsNone(self.fake.event("ms_graph", "home", event_id))
        self.assertEqual(self.fake.writes, [])


if __name__ == "__main__":
    unittest.main()
