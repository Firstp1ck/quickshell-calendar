"""The CalDAV provider against a small server of our own, and the whole way from GNOME Online Accounts to the store."""
from datetime import date
import os
from pathlib import Path
import sys
import tempfile
import traceback
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from caldav import CalDav, Transport
from fake_busctl import password_account, write_state
from fake_caldav import PASSWORD, TASKS, FakeCalDav, ics
from goa import Goa, Login
from helper import event_reply
from locks import SendLock
import model
from store import Store
from sync import Sync
from transport import ProviderError

ZONE = "Europe/Zurich"
MARCH = "2026-02-28T00:00:00Z", "2026-04-02T00:00:00Z"
LUNCH = ("UID:lunch", "DTSTART:20260310T110000Z", "DTEND:20260310T120000Z", "SUMMARY:Lunch", "X-KEEP:1")
WEEKLY = ("UID:w", f"DTSTART;TZID={ZONE}:20260302T090000", f"DTEND;TZID={ZONE}:20260302T100000", "RRULE:FREQ=WEEKLY", "SUMMARY:Standup")
WANTED = {"title": "Hike", "location": "", "notes": "", "all_day": False, "starts": "2026-03-20T09:00:00Z", "ends": "2026-03-20T10:00:00Z",
          "zone": ZONE, "repeat": None, "reminders": None}
NEW = "0123456789abcdef0123456789abcdef"


class Access:
    def __init__(self, address, user="anna"):
        self.login = Login(address, user, PASSWORD)

    def token(self):
        return self.login

    def renew(self, _):
        pass

    refused_again = renew


class CalDavCase(unittest.TestCase):
    def setUp(self):
        zone = patch.dict(os.environ, TZ=ZONE)
        zone.start()
        self.addCleanup(zone.stop)
        errors = patch("sys.stderr")
        self.errors = errors.start()
        self.addCleanup(errors.stop)
        self.fake = self.enterContext(FakeCalDav())
        self.home = self.fake.address + "/dav/cal/anna/home/"
        self.provider = self.connect("/dav/")

    def connect(self, path, address=None):
        return CalDav(Transport(Access((address or self.fake.address) + path)))

    def refused(self, call, *arguments):
        with self.assertRaises(ProviderError) as caught:
            call(*arguments)
        shown = "".join(traceback.format_exception(caught.exception))
        for private in ("marker-", "127.0.0.1"):
            self.assertNotIn(private, shown)
        return caught.exception.code, caught.exception.status

    def read(self):
        return sorted(self.provider.events(self.home, *MARCH), key=lambda each: each["starts"])


class FindTest(CalDavCase):
    def test_calendars(self):
        self.fake.add_calendar("team space", "", writable=False)
        self.fake.add_calendar("tasks", "Tasks", kinds=TASKS)
        self.fake.add_calendar("all", "Any <kind>", kinds="")
        self.assertEqual(self.provider.calendars(), [
            {"provider_calendar_id": self.home, "name": "Home", "writable": True, "main": False},
            {"provider_calendar_id": f"{self.fake.address}/dav/cal/anna/team%20space/", "name": "team space", "writable": False, "main": False},
            {"provider_calendar_id": f"{self.fake.address}/dav/cal/anna/all/", "name": "Any <kind>", "writable": True, "main": False}])

    def test_the_address_can_be_the_server_or_one_calendar(self):
        self.fake.answers["PROPFIND"] = 301, {"Location": "/dav/"}, ""
        self.assertEqual(len(self.connect("").calendars()), 1)
        self.fake.add_calendar("team", "Team")
        self.assertEqual([each["name"] for each in self.connect("/dav/cal/anna/team/").calendars()], ["Team"])
        self.assertEqual(self.refused(self.connect("/nothing").calendars), ("no_access", 404))

    def test_the_password_stays_with_the_server_of_the_account(self):
        with FakeCalDav() as other:
            self.fake.answers["PROPFIND"] = 301, {"Location": other.address + "/dav/"}, ""
            self.assertEqual(self.refused(self.provider.calendars), ("provider_error", None))
            self.assertEqual(self.refused(self.provider.events, other.address + "/dav/cal/anna/home/", *MARCH), ("provider_error", None))
            self.assertEqual(self.refused(self.provider.create, other.address + "/dav/cal/anna/home/", NEW, WANTED), ("provider_error", None))
            self.assertEqual(other.requests, [])
        self.assertEqual(self.refused(self.connect("/dav/", "http://calendar.example").calendars), ("insecure", None))
        login = Login("https://caldav.icloud.com/", "anna", PASSWORD)
        allowed = self.provider.transport._authorization
        self.assertTrue(allowed("https://p12-caldav.icloud.com/1/", login))
        for url in ("https://icloud.com.example/", "https://evil-icloud.com/", "https://caldav.icloud.com@x.example/"):
            with self.subTest(url):
                self.assertEqual(self.refused(allowed, url, login), ("provider_error", None))

    def test_http_links_of_a_server_behind_a_proxy(self):
        transport = Transport(Access("https://Cloud.example:8443/dav"))
        self.assertEqual(transport.url("https://cloud.example:8443/dav", "http://cloud.example/cal/a@b%2fc%C3%A9 d/"),
                         "https://cloud.example:8443/cal/a@b%2Fc%C3%A9%20d/")

    def test_a_wrong_password(self):
        self.fake.password = "other"
        self.assertEqual(self.refused(self.provider.calendars), ("sign_in_needed", 401))


class ReadTest(CalDavCase):
    def test_events(self):
        self.fake.add("lunch", ics(*LUNCH, "LOCATION:Bistro\\, 1", "DESCRIPTION:a\\nb"))
        self.fake.add("weekly", ics(*WEEKLY))
        found = self.read()
        self.assertEqual([each["title"] for each in found if model.months_of(each)[0] == "2026-03"].count("Standup"), 5)
        lunch = next(each for each in found if each["title"] == "Lunch")
        self.assertEqual(lunch, model.event(provider_event_id=self.home + "lunch.ics", version='"1"', all_day=False, starts="2026-03-10T11:00:00Z",
                                            ends="2026-03-10T12:00:00Z", zone="UTC", title="Lunch", location="Bistro, 1", notes="a\nb",
                                            create_id="lunch"))
        first = found[0]
        self.assertEqual((first["provider_event_id"], first["series_id"]), (self.home + "weekly.ics#20260302T080000Z", self.home + "weekly.ics"))
        self.assertEqual(self.provider.event(self.home, first["provider_event_id"]), first)
        body = self.fake.requests[0][3]
        self.assertIn('start="20260228T000000Z" end="20260402T000000Z"', body)

    def test_a_broken_file_does_not_hide_the_others(self):
        self.fake.add("bad", "BEGIN:VCALENDAR\r\nmarker-private")
        self.fake.add("lunch", ics(*LUNCH))
        self.assertEqual([each["title"] for each in self.read()], ["Lunch"])
        written = "".join(str(call.args[0]) for call in self.errors.write.call_args_list)
        self.assertIn("1 calendar files could not be read", written)
        self.assertNotIn("marker-", written)

    def test_a_server_that_sends_the_files_only_when_asked_for_them(self):
        self.fake.with_data = False
        self.fake.add("a & b", ics(*LUNCH))
        self.assertEqual([each["title"] for each in self.read()], ["Lunch"])

    def test_an_incomplete_answer_is_a_problem(self):
        self.fake.answers["REPORT"] = 207, {}, ('<d:multistatus xmlns:d="DAV:"><d:response><d:href>/dav/cal/anna/home/</d:href>'
                                                '<d:status>HTTP/1.1 507 Insufficient Storage</d:status></d:response></d:multistatus>')
        self.assertEqual(self.refused(self.read)[0], "incomplete")
        for text in ("no xml", '<!DOCTYPE x [<!ENTITY a "b">]><x/>'):
            self.fake.answers["REPORT"] = 207, {}, text
            self.assertEqual(self.refused(self.read), ("provider_error", 200))

    def test_who_organises(self):
        guests = ("ATTENDEE:mailto:anna@example.com", "ATTENDEE:mailto:bob@example.com", "ATTENDEE;CUTYPE=ROOM:mailto:room@example.com")
        self.fake.add("own", ics("UID:1", "DTSTART:20260310T080000Z", "ORGANIZER:MAILTO:anna@Example.com", *guests))
        self.fake.add("other", ics("UID:2", "DTSTART:20260311T080000Z", "ORGANIZER;CN=Bob:mailto:bob@example.com", *guests))
        self.assertEqual([(each["view_only"], each["guests"], each["organizer"]) for each in self.read()],
                         [(None, 1, None), ("other_organizer", 0, "Bob")])

    def test_a_mistake_in_the_line_of_the_organizer(self):
        self.fake.add("odd", ics(*LUNCH, 'ORGANIZER;CN=Bo "the boss" Ss:mailto:boss@example.com', 'ATTENDEE;CN="Tim:mailto:tim@example.com'))
        event, = self.read()
        self.assertEqual((event["view_only"], event["organizer"], event["guests"]), ("other_organizer", None, 1))

    def test_an_unknown_rule_is_only_shown(self):
        self.fake.add("x", ics("UID:1", "DTSTART:20260310T080000Z", "RRULE:FREQ=HOURLY"))
        found, = self.read()
        self.assertEqual(found["view_only"], "unknown_rule")
        self.assertEqual(self.refused(self.provider.update, self.home, found["provider_event_id"], found["version"], {"title": "x"}, 0, False),
                         ("refused", None))
        self.assertNotIn("PUT", self.fake.methods())


class WriteTest(CalDavCase):
    def test_create(self):
        made = self.provider.create(self.home, NEW, {**WANTED, "reminders": [10]})
        self.assertEqual((made["provider_event_id"], made["create_id"], made["title"], made["starts"], made["zone"], made["reminders"]),
                         (f"{self.home}{NEW}.ics", NEW, "Hike", "2026-03-20T09:00:00Z", ZONE, [10]))
        self.assertIn(f"DTSTART;TZID={ZONE}:20260320T100000", self.fake.text(NEW))
        self.assertIn(f"TZID:{ZONE}", self.fake.text(NEW))
        self.assertEqual(self.refused(self.provider.create, self.home, NEW, WANTED), ("refused", 412))
        self.assertEqual(self.provider.created(self.home, NEW, None), made)
        # The server gave the file another name.
        self.fake.files["/dav/cal/anna/home/other.ics"] = self.fake.files.pop(f"/dav/cal/anna/home/{NEW}.ics")
        self.assertEqual(self.provider.created(self.home, NEW, None)["provider_event_id"], self.home + "other.ics")
        self.assertIsNone(self.provider.created(self.home, NEW[::-1], None))

    def test_update_changes_only_what_is_wanted(self):
        self.fake.add("lunch", ics(*LUNCH))
        found, = self.read()
        changed = self.provider.update(self.home, found["provider_event_id"], found["version"], {"title": "Brunch"}, 0, False)
        self.assertEqual({**changed, "version": found["version"], "title": "Lunch"}, found)
        old, new = (set(text.split("\r\n")) for text in (ics(*LUNCH), self.fake.text("lunch")))
        self.assertEqual(old - new, {"SUMMARY:Lunch"})
        self.assertEqual({line.split(":")[0] for line in new - old}, {"SUMMARY", "SEQUENCE", "DTSTAMP", "LAST-MODIFIED"})

    def test_another_version_is_never_overwritten(self):
        self.fake.add("lunch", ics(*LUNCH))
        self.fake.add("weekly", ics(*WEEKLY))
        for found in (each for each in self.read() if each["starts"] < "2026-03-11"):
            for call, more in ((self.provider.update, ({"title": "x"}, 0, False)), (self.provider.delete, (0,))):
                self.assertEqual(self.refused(call, self.home, found["provider_event_id"], '"0"', *more), ("refused", 412))
        self.assertNotIn("PUT", self.fake.methods())
        # It changes between the read and the write.
        found = next(each for each in self.read() if each["title"] == "Lunch")
        read = self.provider.transport.file

        def file(url):
            answer = read(url)
            self.fake.add("lunch", ics(*LUNCH, "LOCATION:New"))
            return answer
        with patch.object(self.provider.transport, "file", file):
            self.assertEqual(self.refused(self.provider.update, self.home, found["provider_event_id"], found["version"], {"title": "x"}, 0, False),
                             ("refused", 412))
        self.assertIn("LOCATION:New", self.fake.text("lunch"))

    def test_a_failed_read_after_a_change_is_not_a_failed_change(self):
        self.fake.add("lunch", ics(*LUNCH))
        found, = self.read()
        put = self.provider.transport.put

        def broken(*arguments):
            put(*arguments)
            self.fake.password = "other"
        with patch.object(self.provider.transport, "put", broken):
            self.assertEqual(self.refused(self.provider.update, self.home, found["provider_event_id"], found["version"], {"title": "x"}, 0, False),
                             ("provider_error", None))
        self.assertIn("SUMMARY:x", self.fake.text("lunch"))

    def test_dates_of_a_series(self):
        self.fake.add("weekly", ics(*WEEKLY))
        first, second = self.read()[:2]
        self.provider.delete(self.home, first["provider_event_id"], first["version"], 0)
        self.assertIsNone(self.provider.event(self.home, first["provider_event_id"]))
        self.assertIn(f"EXDATE;TZID={ZONE}:20260302T090000", self.fake.text("weekly"))
        current = self.provider.event(self.home, second["provider_event_id"])
        changed = self.provider.update(self.home, second["provider_event_id"], current["version"], {"title": "Own"}, 0, False)
        self.assertEqual((changed["title"], changed["series_id"]), ("Own", self.home + "weekly.ics"))
        series = self.provider.series(self.home, second["series_id"])
        self.assertEqual((series["title"], series["starts"]), ("Standup", "2026-03-02T08:00:00Z"))
        self.provider.update(self.home, second["series_id"], series["version"], {"title": "Daily"}, 0, True)
        self.assertEqual([each["title"] for each in self.read()][:3], ["Own", "Daily", "Daily"])
        self.provider.delete(self.home, second["series_id"], self.read()[0]["version"], 0)
        self.assertEqual(self.fake.files, {})


class SyncTest(CalDavCase):
    """From the account in GNOME Online Accounts to the store and back."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "goa.json"
        for change in (patch.dict(os.environ, FAKE_BUSCTL_STATE=str(self.state)), patch("sync.today", return_value=date(2026, 3, 10))):
            change.start()
            self.addCleanup(change.stop)
        self.goa(PASSWORD)
        self.folder = Path(folder.name) / "data"
        self.sync = Sync(self.folder, Goa(str(ROOT / "tests/fake_busctl.py")), {})
        self.fake.add("lunch", ics(*LUNCH))

    def goa(self, password):
        write_state(self.state, [password_account("account_1", self.fake.address + "/dav/", "owncloud", token=password)])

    def shown(self):
        with Store(self.folder) as store:
            self.account, = store.accounts()
            return store.range("2026-03-01", "2026-04-01", ZONE)[0]

    def test_read_change_and_delete(self):
        self.sync.run()
        lunch, = self.shown()
        self.assertEqual((lunch["title"], self.account["problem"], self.account["provider"]), ("Lunch", None, "owncloud"))
        self.assertNotIn(b"marker-pass", b"".join(path.read_bytes() for path in self.folder.iterdir() if path.is_file()))
        seen = event_reply(lunch, ZONE)
        with Store(self.folder) as store:
            store.queue_update("1" * 32, lunch["key"], seen, {**seen, "title": "Brunch"}, ZONE)
            store.queue_create("2" * 32, lunch["calendar_id"], WANTED)
        self.sync.send()
        self.assertEqual([(each["title"], each["entry"]) for each in self.shown()], [("Brunch", None), ("Hike", None)])
        self.assertIn("SUMMARY:Brunch", self.fake.text("lunch"))
        lunch = self.shown()[0]
        with Store(self.folder) as store:
            store.queue_delete("3" * 32, lunch["key"], event_reply(lunch, ZONE), ZONE)
        self.sync.send()
        self.assertEqual([each["title"] for each in self.shown()], ["Hike"])
        self.assertEqual(len(self.fake.files), 1)

    def test_a_change_from_both_sides_asks_the_user(self):
        self.sync.run()
        lunch, = self.shown()
        seen = event_reply(lunch, ZONE)
        with Store(self.folder) as store:
            store.queue_update("1" * 32, lunch["key"], seen, {**seen, "title": "Brunch"}, ZONE)
        self.fake.add("lunch", ics(*LUNCH[:3], "SUMMARY:Dinner"))
        self.sync.send()
        self.assertEqual(self.shown()[0]["entry"]["state"], "conflict")
        self.assertIn("SUMMARY:Dinner", self.fake.text("lunch"))

    def test_a_series_made_of_the_event_is_never_touched(self):
        series = ics(*LUNCH, "RRULE:FREQ=DAILY;COUNT=5")
        for number, kind in enumerate(("update", "delete"), 1):
            with self.subTest(kind=kind):
                self.fake.add("lunch", ics(*LUNCH))
                self.sync.run()
                lunch, = self.shown()
                seen = event_reply(lunch, ZONE)
                with Store(self.folder) as store:
                    if kind == "update":
                        store.queue_update(f"{number:032}", lunch["key"], seen, {**seen, "start_time": "15:00", "end_time": "16:00"}, ZONE)
                    else:
                        store.queue_delete(f"{number:032}", lunch["key"], seen, ZONE)
                self.fake.add("lunch", series)
                self.sync.send()
                self.assertEqual(self.fake.text("lunch"), series)
                with Store(self.folder) as store:
                    self.assertEqual([each["entry"]["state"] for each in store.edits()], ["conflict"] * (kind == "update"))
                    for each in store.edits():
                        with SendLock(self.folder) as lock:
                            store.discard(each["entry"]["operation_id"], lock)

    def test_a_changed_password(self):
        self.fake.password = "marker-new"
        self.sync.run()
        self.assertEqual(self.shown(), [])
        self.assertEqual(self.account["problem"], "provider_error")
        self.goa("marker-new")
        self.sync.run()
        self.assertEqual(len(self.shown()), 1)
        self.assertIsNone(self.account["problem"])


if __name__ == "__main__":
    unittest.main()
