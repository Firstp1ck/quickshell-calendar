import io
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_busctl import CLIENT_SECRET, account, write_state
from deployment import DeploymentError
from fake_provider import FakeProvider
from goa import Goa
from helper import Helper, same_events
from locks import AccountsLock, ReadLock, SendLock
import model
from store import Store
from test_fake_provider import google

ANNA = model.key("account_1", "google", "anna@example.com")
FAKE = str(ROOT / "tests/fake_busctl.py")


class HelperCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.data = self.root / "data/quickshell-calendar"
        self.state = self.root / "goa.json"
        self.environment = dict(XDG_DATA_HOME=str(self.root / "data"), XDG_CONFIG_HOME=str(self.root / "config"),
                                FAKE_BUSCTL_STATE=str(self.state), TZ="Europe/Zurich")
        environment = patch.dict(os.environ, self.environment)
        environment.start()
        self.addCleanup(environment.stop)
        write_state(self.state, [account("account_1")])
        self.fake = self.enterContext(FakeProvider())
        for name in ("club", "extra", "home"):
            self.fake.add_calendar("google", name, name.title(), writable=name != "club", main=name == "home")
        self.addresses = {"google": self.fake.google, "ms_graph": self.fake.microsoft}
        self.output = io.BytesIO()
        self.helper = self.new_helper()

    def new_helper(self):
        helper = Helper(self.data, Goa(FAKE), self.output, self.addresses)
        self.addCleanup(helper.close)
        return helper

    def ask(self, name, **fields):
        """Return the reply, and keep the pushes sent with it."""
        self.output.seek(0)
        self.output.truncate()
        self.helper.answer(json.dumps({"id": 1, "request": name, **fields}).encode())
        *self.pushes, reply = [json.loads(line) for line in self.output.getvalue().splitlines()]
        self.assertEqual(reply.pop("reply"), 1)
        return reply

    def add_calendars(self):
        self.ask("accounts")
        with Store(self.data) as store:
            revision = store.account_revision(ANNA)
            store.replace_calendars(ANNA, [
                {"provider_calendar_id": "club", "name": "Club", "writable": False, "main": False},
                {"provider_calendar_id": "extra", "name": "Extra", "writable": True, "main": False},
                {"provider_calendar_id": "home", "name": "Home", "writable": True, "main": True}], revision)


class RequestTest(HelperCase):
    def test_unreachable_goa_changes_nothing(self):
        self.add_calendars()
        before = self.ask("accounts")
        self.assertEqual((before["goa_problem"], self.pushes), (None, []))
        write_state(self.state, [], available=False)
        reply = self.ask("accounts")
        self.assertEqual(reply["goa_problem"]["code"], "goa_unavailable")
        self.assertEqual(reply["accounts"], before["accounts"])
        self.assertEqual(len(self.ask("calendars")["calendars"]), 3)
        write_state(self.state, [])
        self.assertEqual(self.ask("accounts")["accounts"], [])
        self.assertIn("accounts", self.pushes[0]["what"])

    def test_default_calendar(self):
        self.assertIsNone(self.ask("calendars")["default_calendar"])
        self.add_calendars()
        self.assertEqual(self.ask("calendars")["default_calendar"], model.key(ANNA, "home"))
        settings = self.ask("settings")
        for name, default in (("extra", "extra"), ("club", "home")):
            settings["settings"]["default_calendar"] = model.key(ANNA, name)
            settings = self.ask("save_settings", settings=settings["settings"], revision=settings["revision"])
            self.assertTrue(settings["ok"])
            self.assertEqual(self.ask("calendars")["default_calendar"], model.key(ANNA, default))

    def add_events(self, months, *events):
        """Store a read of the only shown calendar."""
        home = model.key(ANNA, "home")
        with Store(self.data) as store:
            for calendar in ("club", "extra"):
                store.set_calendar_visible(model.key(ANNA, calendar), False)
            store.replace_months(home, months, [
                model.event(provider_event_id=title, version=starts, title=title, all_day=False, starts=starts, ends=ends, zone="UTC")
                for title, starts, ends in events], store.calendar_revision(home))

    def range(self, start, end):
        reply = self.ask("range", generation=1, start=start, end=end)
        return [each["title"] for each in reply["events"]], reply["coverage"]["complete"]

    def test_the_same_event_in_several_calendars_is_named(self):
        def event(calendar, title="Fair", **changes):
            values = {"provider_event_id": f"{calendar}{len(events)}", "version": "1", "title": title, "all_day": True,
                      "starts": "2026-03-10", "ends": "2026-03-11", **changes}
            events.append({**model.event(**values), "key": f"{calendar}{len(events)}", "calendar_id": calendar,
                           "account_id": "account", "entry": None})
            return events[-1]

        def groups():
            return [[each["key"] for each in group] for group in same_events(events)]
        events = []
        event("a", view_only="read_only_calendar"), event("b", "  FAIR "), event("c")
        self.assertEqual(groups(), [["b1", "c2", "a0"]])
        for changes in ({"title": "Fairs"}, {"ends": "2026-03-12"}, {"starts": "2026-03-09"},
                        {"all_day": False, "starts": "2026-03-10T00:00:00Z", "ends": "2026-03-11T00:00:00Z"}):
            with self.subTest(changes=changes):
                events = []
                event("a"), event("b", **changes)
                self.assertEqual(groups(), [["a0"], ["b1"]])
        events = []
        event("a", ""), event("b", " ")
        self.assertEqual(groups(), [["a0"], ["b1"]])
        # Two in one calendar stay two.
        events = []
        event("a"), event("a"), event("b")
        self.assertEqual(groups(), [["a0", "b2"], ["a1"]])
        events[0]["entry"] = {"state": "conflict"}
        self.assertEqual(groups(), [["a0"], ["a1", "b2"]])

    def test_range_names_the_same_events(self):
        self.add_calendars()
        with Store(self.data) as store:
            for name in ("home", "extra", "club"):
                calendar = model.key(ANNA, name)
                store.replace_months(calendar, ["2026-03"], [
                    model.event(provider_event_id="e", version="1", title="Fair", all_day=True, starts="2026-03-10", ends="2026-03-11")],
                    store.calendar_revision(calendar))
            store.set_calendar_visible(model.key(ANNA, "club"), False)
        reply = self.ask("range", generation=1, start="2026-03-01", end="2026-04-01")
        keys = {model.key(ANNA, name, "e") for name in ("home", "extra")}
        self.assertEqual({each["key"] for each in reply["events"]}, keys)
        self.assertEqual([set(group) for group in reply["same"]], [keys])

    def test_events_are_ordered_by_real_time(self):
        self.add_calendars()
        self.add_events(["2026-03"], ("A", "2026-03-10T08:00:00Z", "2026-03-10T09:00:00Z"),
                        ("Z", "2026-03-10T08:00:00Z", "2026-03-10T11:00:00Z"), ("M", "2026-03-10T07:00:00Z", "2026-03-10T07:30:00Z"))
        self.assertEqual(self.range("2026-03-10", "2026-03-11"), (["M", "Z", "A"], True))
        # 02:30 to 02:15 is 45 minutes long in the night clocks go back, and 02:30 to 02:45 only 15.
        self.add_events(["2026-10"], ("Short", "2026-10-25T00:30:00Z", "2026-10-25T00:45:00Z"),
                        ("Long", "2026-10-25T00:30:00Z", "2026-10-25T01:15:00Z"))
        self.assertEqual(self.range("2026-10-25", "2026-10-26"), (["Long", "Short"], True))

    def test_days_that_need_reading_again_are_not_complete(self):
        self.add_calendars()
        self.add_events(["2026-03", "2026-04"], ("Trip", "2026-03-31T20:00:00Z", "2026-04-01T02:00:00Z"))
        self.assertEqual(self.range("2026-03-01", "2026-04-01"), (["Trip"], True))
        self.add_events(["2026-04"], ("Trip", "2026-03-31T21:00:00Z", "2026-04-01T02:00:00Z"))
        self.assertEqual(self.range("2026-03-01", "2026-04-01"), (["Trip"], False))

    def test_accounts_are_read_by_one_process_at_a_time(self):
        self.add_calendars()
        with patch("store.ACCOUNTS_LOCK_SECONDS", 0.1), AccountsLock(self.data, 1):
            self.assertEqual(self.ask("accounts")["code"], "busy")

    def test_visibility_and_switching_off_survive_a_restart(self):
        self.add_calendars()
        home = model.key(ANNA, "home")
        self.assertTrue(self.ask("set_calendar_visible", calendar=home, visible=False)["ok"])
        self.assertEqual(self.pushes, [{"event": "changed", "what": ["calendars", "events"]}])
        self.assertTrue(self.ask("set_account_enabled", account=ANNA, enabled=False)["ok"])
        self.helper = self.new_helper()
        self.assertEqual(self.ask("accounts")["accounts"][0]["state"], "off")
        self.assertEqual({each["calendar"]: each["visible"] for each in self.ask("calendars")["calendars"]}[home], False)
        self.assertEqual(self.ask("set_calendar_visible", calendar="other", visible=False)["code"], "not_found")
        self.assertEqual(self.ask("set_account_enabled", account="other", enabled=False)["code"], "not_found")

    def test_switching_off_waits_for_a_running_send(self):
        self.add_calendars()
        with patch("helper.SEND_LOCK_SECONDS", 0.1), SendLock(self.data):
            self.assertEqual(self.ask("set_account_enabled", account=ANNA, enabled=False)["code"], "busy")
        self.assertEqual(self.ask("accounts")["accounts"][0]["state"], "active")

    def test_settings_conflict(self):
        first = self.ask("settings")
        wanted = {**first["settings"], "first_weekday": "sunday"}
        self.assertTrue(self.ask("save_settings", settings=wanted, revision=first["revision"])["ok"])
        self.assertEqual(self.ask("save_settings", settings=wanted, revision=first["revision"])["code"], "settings_changed")
        self.assertEqual(self.ask("hello")["settings"], wanted)

    def save(self, **changes):
        now = self.ask("settings")
        return self.ask("save_settings", settings={**now["settings"], **changes}, revision=now["revision"])

    def test_background_sync_switches_the_installed_timer(self):
        programs, log = self.root / "programs", self.root / "log"
        programs.mkdir()
        fake = programs / "systemctl"
        fake.write_text(f'#!/bin/sh\necho "$*" >> {log}\n')
        fake.chmod(0o755)
        with patch.dict(os.environ, PATH=str(programs)):
            reply = self.save(background_sync=False)
            self.assertEqual((reply["installed"], reply["problem"], log.exists()), (False, None, False))
            timer = self.root / "config/systemd/user/quickshell-calendar-sync.timer"
            timer.parent.mkdir(parents=True)
            timer.touch()
            self.assertTrue(self.save(first_weekday="sunday")["installed"])
            self.assertFalse(log.exists())
            self.save(background_sync=True)
            self.save(background_sync=False)
            name = timer.name
            self.assertEqual(log.read_text().splitlines(),
                             [f"--user enable {name}", f"--user restart {name}", f"--user disable --now {name}"])
            fake.write_text("#!/bin/sh\necho No bus >&2\nexit 1\n")
            reply = self.save(background_sync=True)
            self.assertEqual((reply["ok"], reply["problem"]["code"]), (True, "timer_failed"))
            self.assertIn("No bus", reply["problem"]["message"])
            fake.unlink()
            self.assertEqual(self.save(background_sync=False)["problem"]["code"], "timer_failed")
        self.assertFalse(self.ask("settings")["settings"]["background_sync"])

    def test_broken_requests_get_one_clean_reply(self):
        lines = [b"", b"{", b"[]", b"3", b"\xff\xfe", b"[" * 100_000, b'{"id": true, "request": "hello"}',
                 b'{"id": 1}', b'{"id": 1, "request": ["hello"]}', b'{"id": 1, "request": "dance"}',
                 b'{"id": 1, "request": "range"}', b'{"id": 1, "request": "set_account_enabled", "account": "a", "enabled": 1}',
                 b'{"id": 1, "request": "save_settings", "settings": {}, "revision": ""}']
        for limits in (("2026-03-01", "2026-03-01"), ("2026-03-01", "2027-12-01"), ("2026-W10-1", "2026-W11-1"), ("20260301", "20260302")):
            lines.append(json.dumps({"id": 1, "request": "range", "generation": 1, "start": limits[0], "end": limits[1]}).encode())
        for line in lines:
            with self.subTest(line=line[:60]):
                self.output.seek(0)
                self.output.truncate()
                self.helper.answer(line)
                reply, = [json.loads(each) for each in self.output.getvalue().splitlines()]
                self.assertEqual(reply["ok"], False)
                self.assertIn(reply["code"], ("bad_request", "unknown_request", "invalid"))

    def test_unexpected_errors_do_not_show_their_text(self):
        def fail(_request):
            raise OSError("Secret dinner with Lea")
        self.helper.requests["hello"] = fail
        with patch("sys.stderr", io.StringIO()) as log:
            self.assertEqual(self.ask("hello")["code"], "internal")
        self.assertEqual(log.getvalue(), "request failed: OSError\n")
        self.assertNotIn(b"Secret", self.output.getvalue())


    def test_links_open_in_the_browser(self):
        self.add_calendars()
        home = model.key(ANNA, "home")
        with Store(self.data) as store:
            store.replace_months(home, ["2026-03"], [
                model.event(provider_event_id=name, version="1", all_day=True, starts="2026-03-10", ends="2026-03-11", link=link)
                for name, link in (("good", "https://calendar.example.com/1"), ("bad", "file:///etc/passwd"))],
                store.calendar_revision(home))
        programs = self.root / "programs"
        programs.mkdir()
        opened = self.root / "opened"
        with patch.dict(os.environ, PATH=str(programs)):
            self.assertEqual(self.ask("open_link", key=model.key(home, "good"))["code"], "not_found")
            self.assertEqual(self.ask("open_link", key=model.key(ANNA, "home", "bad"))["code"], "bad_link")
            self.assertEqual(self.ask("open_link", key=model.key(ANNA, "home", "good"))["code"], "missing_program")
            (programs / "xdg-open").write_text(f'#!/bin/sh\necho "$*" > {opened}.new\n/bin/mv {opened}.new {opened}\n')
            (programs / "xdg-open").chmod(0o755)
            self.assertEqual(self.ask("open_link", key=model.key(ANNA, "home", "good")), {"ok": True})
        deadline = time.monotonic() + 10
        while not opened.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(opened.read_text(), "https://calendar.example.com/1\n")

    def test_install(self):
        with patch("deployment.install_app") as install_app:
            timer = self.root / "config/systemd/user/quickshell-calendar-sync.timer"
            install_app.side_effect = lambda: (timer.parent.mkdir(parents=True), timer.touch(), [])[-1]
            self.assertFalse(self.ask("settings")["installed"])
            reply = self.ask("install")
            self.assertEqual((reply["ok"], reply["installed"], reply["problem"]), (True, True, None))
            install_app.side_effect = None
            install_app.return_value = ["No timer.", "No reminders."]
            self.assertEqual(self.ask("install")["problem"], {"code": "background_off", "message": "No timer. No reminders."})
            for error in (DeploymentError("Not ours: /x"), OSError(28, "No space left on device")):
                install_app.side_effect = error
                reply = self.ask("install")
                self.assertEqual(reply["code"], "install_failed")
                self.assertIn(str(error), reply["message"])

    def test_online_accounts_open_with_the_program_that_exists(self):
        programs = self.root / "programs"
        programs.mkdir()
        opened = self.root / "opened"
        with patch.dict(os.environ, PATH=str(programs)):
            reply = self.ask("open_accounts")
            self.assertEqual(reply["code"], "missing_program")
            self.assertIn("gnome-online-accounts-gtk", reply["message"])
            for name, line in (("gnome-control-center", "gnome-control-center online-accounts\n"),
                               ("gnome-online-accounts-gtk", "gnome-online-accounts-gtk \n")):
                with self.subTest(program=name):
                    (programs / name).write_text(f'#!/bin/sh\necho "{name} $*" > {opened}.new\n/bin/mv {opened}.new {opened}\n')
                    (programs / name).chmod(0o755)
                    self.assertEqual(self.ask("open_accounts"), {"ok": True})
                    deadline = time.monotonic() + 10
                    while not opened.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertEqual(opened.read_text(), line)
                    opened.unlink()

    def test_one_event_is_found_whatever_its_date(self):
        self.add_calendars()
        self.add_events(["2026-03"], ("Trip", "2026-03-10T08:00:00Z", "2026-03-10T09:00:00Z"))
        key = model.key(ANNA, "home", "Trip")
        shown = self.ask("range", generation=1, start="2026-03-10", end="2026-03-11")["events"]
        self.assertEqual(self.ask("event", key=key, calendar=model.key(ANNA, "home")), {"ok": True, "event": shown[0]})
        self.ask("set_calendar_visible", calendar=model.key(ANNA, "home"), visible=False)
        self.assertEqual(self.ask("event", key=key, calendar=model.key(ANNA, "home"))["event"]["title"], "Trip")
        self.assertEqual(self.ask("event", key="other", calendar=model.key(ANNA, "home"))["code"], "not_found")
        self.ask("set_account_enabled", account=ANNA, enabled=False)
        self.assertEqual(self.ask("event", key="other", calendar=model.key(ANNA, "home"))["code"], "account_inactive")

    def test_one_background_read_at_a_time(self):
        self.ask("accounts")
        with ReadLock(self.data):
            self.assertEqual(self.ask("sync"), {"ok": True, "started": False})
        self.assertEqual(self.fake.requests, [])


class EditTest(HelperCase):
    """Saving and what the window can do with an edit. Nothing runs in the background unless a test starts it."""

    FIELDS = {"title": "Hike", "location": "", "notes": "", "all_day": False, "start_date": "2026-03-12", "start_time": "09:00",
              "end_date": "2026-03-12", "end_time": "10:00", "repeat": None, "reminders": None}

    def setUp(self):
        super().setUp()
        self.enterContext(patch("sync.today", return_value=model.date(2026, 3, 10)))
        self.home = model.key(ANNA, "home")
        self.fake.add_event("google", "home", google("Lunch"))
        self.fake.add_event("google", "home", {**google("Team", "2026-03-04T09:00:00+01:00", "2026-03-04T09:30:00+01:00"),
                                               "recurrence": ["RRULE:FREQ=WEEKLY"]})
        self.helper.sync.run()
        self.background = self.enterContext(patch.object(Helper, "background"))

    def events(self, title):
        reply = self.ask("range", generation=1, start="2026-03-01", end="2026-04-01")
        return [each for each in reply["events"] if each["title"] == title]

    def save(self, number, key=None, scope="event", seen=None, **changes):
        fields = {name: (seen or self.FIELDS)[name] for name in self.FIELDS}
        return self.ask("save_event", operation_id=f"{number:032x}", key=key, scope=scope,
                        calendar=None if key else self.home, fields={**fields, **changes}, seen=seen)

    def test_a_reply_means_stored_and_sending_follows(self):
        self.assertEqual(self.save(1), {"ok": True, "key": f"{1:032x}"})
        self.assertEqual(self.pushes, [{"event": "changed", "what": ["accounts", "events"]}])
        self.background.assert_called_once_with(self.helper._send)
        self.assertEqual((self.events("Hike")[0]["edit"]["state"], self.fake.writes), ("waiting", []))
        # The reply was lost, and the window asks again.
        self.assertEqual(self.save(1), {"ok": True, "key": f"{1:032x}"})
        self.helper.sync.send()
        self.save(1)
        self.helper.sync.send()
        self.assertEqual(len(self.fake.writes), 1)
        sent, = self.events("Hike")
        self.assertIsNone(sent["edit"])

    def test_save_and_delete_repeated_after_a_restart(self):
        event, = self.events("Lunch")
        for number, ask in ((1, lambda: self.save(1, event["key"], seen=event, title="Brunch")),
                            (2, lambda: self.ask("delete_event", operation_id=f"{2:032x}", key=event["key"], scope="event", seen=event))):
            self.assertTrue(ask()["ok"])
            self.helper.sync.send()
            self.helper = self.new_helper()
            self.assertTrue(ask()["ok"])
            self.helper.sync.send()
            self.assertEqual(len(self.fake.writes), number)
            event = next(iter(self.events("Brunch")), None)
        self.assertEqual((self.events("Lunch"), event), ([], None))

    def test_a_whole_series(self):
        date = self.events("Team")[1]
        series = self.ask("load_series", key=date["key"])["series"]
        self.assertEqual((series["start_date"], series["series"], series["repeat"]), ("2026-03-04", True, None))
        self.assertNotEqual(series["key"], date["key"])
        self.assertTrue(self.save(1, series["key"], "series", series, title="Everyone")["ok"])
        self.assertEqual(len(self.events("Everyone")), 4)
        self.assertEqual(self.save(2, date["key"], seen=date, title="One")["code"], "series_busy")
        self.helper.sync.send()
        self.assertEqual(len(self.events("Everyone")), 4)
        series = self.ask("load_series", key=date["key"])["series"]
        self.assertEqual(series["title"], "Everyone")
        self.assertEqual(self.ask("load_series", key=series["key"])["series"], series)
        self.assertTrue(self.ask("delete_event", operation_id=f"{3:032x}", key=series["key"], scope="series", seen=series)["ok"])
        self.helper.sync.send()
        self.assertEqual((self.events("Everyone"), [each["method"] for each in self.fake.writes]), ([], ["PATCH", "DELETE"]))

    def test_an_open_edit_only_takes_requests_of_its_own_scope(self):
        date, other = self.events("Team")[:2]
        series = self.ask("load_series", key=date["key"])["series"]
        self.save(1, series["key"], "series", series, title="Everyone")
        master, = [each for account in self.ask("accounts")["accounts"] for each in account["edits"]]
        delete = lambda number, event, scope: self.ask("delete_event", operation_id=f"{number:032x}", key=event["key"], scope=scope, seen=event)
        self.assertEqual(delete(2, master, "event")["code"], "bad_request")
        self.assertEqual(self.save(3, master["key"], "event", master, title="One")["code"], "bad_request")
        with Store(self.data) as store:
            self.assertEqual([(each["entry"]["operation"], each["entry"]["wanted"]) for each in store.edits()], [("update", {"title": "Everyone"})])
        # With the right scope the open edit is enough, also without a connection and after a restart.
        self.helper = self.new_helper()
        self.fake.requests.clear()
        self.assertTrue(self.save(4, master["key"], "series", master, title="All")["ok"])
        self.assertTrue(delete(5, master, "series")["ok"])
        self.assertEqual(self.fake.requests, [])
        self.ask("discard_edit", operation_id=f"{1:032x}")
        self.assertTrue(self.save(6, other["key"], "event", other, title="One")["ok"])
        self.assertEqual(self.save(7, other["key"], "series", other, title="All")["code"], "bad_request")
        self.assertTrue(self.save(8, other["key"], "event", {**other, "title": "One"}, title="Two")["ok"])
        self.assertTrue(delete(9, other, "event")["ok"])
        self.helper.sync.send()
        self.assertEqual((len(self.events("Team")), [each["method"] for each in self.fake.writes]), (3, ["DELETE"]))

    def test_an_event_that_is_only_not_stored_is_not_called_deleted(self):
        lunch, date = self.events("Lunch")[0], self.events("Team")[0]
        series = self.ask("load_series", key=date["key"])["series"]

        def codes():
            found = []
            for number, (event, scope) in enumerate(((lunch, "event"), (date, "event"), (series, "series"))):
                found.append(self.save(10 + number, event["key"], scope, event, title="Mine")["code"])
                found.append(self.ask("delete_event", operation_id=f"{20 + number:032x}", key=event["key"], scope=scope, seen=event)["code"])
            return set(found)
        for restarted in (False, True):
            with self.subTest(restarted=restarted):
                self.assertTrue(self.ask("set_account_enabled", account=ANNA, enabled=False)["ok"])
                if restarted:
                    self.helper = self.new_helper()
                self.assertEqual(codes(), {"account_inactive"})
                self.ask("set_account_enabled", account=ANNA, enabled=True)
                # On again, but its events were not read yet.
                self.assertEqual(self.save(1, lunch["key"], seen=lunch, title="Mine")["code"], "busy")
                self.helper.sync.run()
                self.assertEqual(len(self.events("Lunch")), 1)
        write_state(self.state, [account("account_1", calendar_disabled=True)])
        self.ask("accounts")
        self.assertEqual(codes(), {"account_inactive"})
        write_state(self.state, [])
        self.ask("accounts")
        self.assertEqual(codes(), {"account_inactive"})
        write_state(self.state, [account("account_1")])
        self.helper.sync.run()
        self.fake.remove_calendar("google", "home")
        self.helper.sync.run()
        self.assertEqual(codes(), {"account_inactive"})

    def test_an_event_deleted_elsewhere_is_not_found(self):
        event, = self.events("Lunch")
        with Store(self.data) as store:
            event_id = store.find(event["key"])["provider_event_id"]
        self.fake.change_event("google", "home", event_id, None)
        self.helper.sync.run()
        self.assertEqual(self.save(1, event["key"], seen=event, title="Mine")["code"], "not_found")
        self.assertEqual(self.ask("delete_event", operation_id=f"{2:032x}", key=event["key"], scope="event", seen=event)["code"], "not_found")

    def test_a_series_opened_before_a_restart(self):
        date = self.events("Team")[0]
        series = self.ask("load_series", key=date["key"])["series"]
        self.helper = self.new_helper()
        self.assertTrue(self.save(1, series["key"], "series", series, title="Everyone")["ok"])
        self.helper.sync.send()
        self.assertEqual(len(self.events("Everyone")), 4)
        series = self.ask("load_series", key=date["key"])["series"]
        self.fake.change_event("google", "home", self.series_id(), {"summary": "Changed elsewhere"})
        self.helper = self.new_helper()
        self.assertEqual(self.save(2, series["key"], "series", series, title="Everybody")["code"], "changed_again")
        self.assertEqual(self.save(3, "unknown", "series", series, title="Everybody")["code"], "changed_again")

    def series_id(self):
        with Store(self.data) as store:
            return next(each["series_id"] for each in store.range("2026-03-01", "2026-04-01", "Europe/Zurich")[0] if each["series_id"])

    def test_a_series_that_cannot_be_loaded(self):
        key = self.events("Team")[0]["key"]
        self.assertEqual(self.ask("load_series", key="unknown")["code"], "not_found")
        self.assertEqual(self.ask("load_series", key=self.events("Lunch")[0]["key"])["code"], "bad_request")
        self.fake.fault(status=403)
        self.assertEqual(self.ask("load_series", key=key), {"ok": False, "code": "offline", "message": "The provider refused access."})
        self.addresses["google"], address = "http://127.0.0.1:1", self.addresses["google"]
        self.assertEqual(self.ask("load_series", key=key)["message"], "No connection.")
        self.addresses["google"] = address
        self.fake.change_event("google", "home", self.series_id(), None)
        self.assertEqual(self.ask("load_series", key=key)["code"], "not_found")

    def test_broken_edits_are_refused(self):
        event, = self.events("Lunch")
        good = {"operation_id": "a" * 32, "key": event["key"], "scope": "event", "calendar": None,
                "fields": {name: event[name] for name in self.FIELDS}, "seen": event}
        for change in ({"operation_id": "short"}, {"operation_id": "G" * 32}, {"scope": "all"}, {"seen": None}, {"fields": None},
                       {"key": None}, {"key": None, "calendar": self.home, "scope": "series"}):
            with self.subTest(**change):
                self.assertEqual(self.ask("save_event", **{**good, **change})["code"], "bad_request")
        self.assertEqual(self.save(1, end_time="08:00")["code"], "invalid")
        self.assertEqual(self.ask("send_edits", operation_ids=[1])["code"], "bad_request")
        self.assertEqual(self.ask("discard_edit", operation_id=None)["code"], "bad_request")
        self.assertEqual(self.ask("resolve_conflict", operation_id="a" * 32, choice="keep_mine", shown_version=None,
                                  new_operation_id=None)["code"], "not_found")
        self.background.assert_not_called()

    def test_a_conflict_is_shown_and_resolved(self):
        event, = self.events("Lunch")
        self.save(1, event["key"], seen=event, title="Brunch")
        with Store(self.data) as store:
            event_id = store.find(event["key"])["provider_event_id"]
        self.fake.change_event("google", "home", event_id, {"location": "Bern", "attendees": [{"email": "lea@example.com"}]})
        self.helper.sync.send()
        edit = self.events("Brunch")[0]["edit"]
        self.assertEqual((edit["state"], edit["choices"], edit["theirs"]["location"]), ("conflict", ["keep_mine", "keep_theirs"], "Bern"))
        self.assertEqual(edit["theirs"]["guests"], 1)
        resolve = lambda version: self.ask("resolve_conflict", operation_id=edit["operation_id"], choice="keep_mine",
                                           shown_version=version, new_operation_id=None)
        self.assertEqual(resolve("old")["code"], "changed_again")
        self.assertEqual(resolve(edit["theirs"]["version"]), {"ok": True})
        self.background.assert_called_with(self.helper._send)
        self.helper.sync.send()
        shown, = self.events("Brunch")
        self.assertEqual((shown["edit"], shown["location"]), (None, "Bern"))

    def test_a_failed_edit_is_sent_again_or_discarded(self):
        self.fake.fault(method="POST", status=400)
        self.save(1)
        self.helper.sync.send()
        self.assertEqual(self.events("Hike")[0]["edit"]["code"], "refused")
        self.assertEqual(self.ask("send_edits", operation_ids=[f"{1:032x}"]), {"ok": True})
        self.background.assert_called_with(self.helper._send)
        self.helper.sync.send()
        self.assertIsNone(self.events("Hike")[0]["edit"])
        self.save(2, title="Walk")
        with patch("helper.SEND_LOCK_SECONDS", 0.1), SendLock(self.data):
            self.assertEqual(self.ask("discard_edit", operation_id=f"{2:032x}")["code"], "busy")
        self.assertEqual(self.ask("discard_edit", operation_id=f"{2:032x}"), {"ok": True})
        self.helper.sync.send()
        self.assertEqual((self.events("Walk"), len(self.fake.writes)), ([], 2))


RUN = """
import json, sys
sys.path.insert(0, sys.argv[1])
import helper
from goa import Goa
helper.serve(helper.Helper(helper.data_folder(), Goa(sys.argv[2]), sys.stdout.buffer, json.loads(sys.argv[3])), sys.stdin.buffer)
"""


class SyncingTest(HelperCase):
    """The helper as a process of its own, against the local provider."""

    def setUp(self):
        super().setUp()
        self.fake.add_event("google", "home", google("Lunch with Lea"))
        self.start()

    def start(self):
        self.command = [sys.executable, "-c", RUN, str(ROOT / "quickshell/calendar"), FAKE, json.dumps(self.addresses)]
        self.process = subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.messages, self.seen, self.next_id = queue.Queue(), [], 0
        self.reader = threading.Thread(target=self.read_messages, daemon=True)
        self.reader.start()
        self.addCleanup(self.end)

    def read_messages(self):
        for line in self.process.stdout:
            self.messages.put(json.loads(line))

    def end(self):
        """Close stdin and return how long the process took to end."""
        began = time.monotonic()
        if not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(10)
        finally:
            self.process.kill()
            self.reader.join(5)
            if not self.process.stderr.closed:
                self.log = self.process.stderr.read()
            self.process.stderr.close()
            self.process.stdout.close()
        return time.monotonic() - began

    def wait(self, wanted, seconds=10):
        """The next message that `wanted` accepts."""
        deadline = time.monotonic() + seconds
        while True:
            message = self.messages.get(timeout=max(0.01, deadline - time.monotonic()))
            self.seen.append(message)
            if wanted(message):
                return message

    def send(self, name, **fields):
        self.next_id += 1
        self.process.stdin.write(json.dumps({"id": self.next_id, "request": name, **fields}).encode() + b"\n")
        self.process.stdin.flush()
        return self.wait(lambda message, number=self.next_id: message.get("reply") == number)

    def month(self, month="2026-03", end="2026-04"):
        reply = self.send("range", generation=1, start=f"{month}-01", end=f"{end}-01")
        return [each["title"] for each in reply["events"]], reply["coverage"]["complete"], reply["coverage"]["loading"]

    @staticmethod
    def changed(what):
        return lambda message: message.get("event") == "changed" and what in message["what"]

    @staticmethod
    def status(**values):
        return lambda message: message.get("event") == "status" and values.items() <= message.items()

    def test_sync_reports_its_progress(self):
        self.send("hello")
        first = self.wait(self.status())
        self.assertEqual((first["syncing"], first["offline"], first["synced_at"], first["sign_in"]), (False, False, None, []))
        self.assertTrue(self.send("sync")["started"])
        self.wait(self.status(syncing=True))
        done = self.wait(self.status(syncing=False))
        self.assertIsNotNone(done["synced_at"])
        self.assertLessEqual({"accounts", "calendars", "events"},
                             {what for each in self.seen if each.get("event") == "changed" for what in each["what"]})
        self.assertEqual(len(self.send("calendars")["calendars"]), 3)

    def test_a_missing_month_is_read_once(self):
        self.send("sync")
        self.wait(self.changed("accounts"))
        self.wait(lambda message: self.changed("events")(message) and len(self.send("calendars")["calendars"]) == 3)
        deadline = time.monotonic() + 10
        while (shown := self.month()) != (["Lunch with Lea"], True, False):
            self.assertLess(time.monotonic(), deadline, shown)
            if shown[2]:
                self.wait(self.changed("events"))
        reads = [each for each in self.fake.requests if each["path"].endswith("/events") and each["query"]["timeMin"].startswith("2026-02-28")]
        self.assertEqual(len(reads), 3)
        self.assertEqual(self.fake.writes, [])

    def test_a_month_that_cannot_be_read_is_not_asked_for_again_and_again(self):
        self.send("sync")
        self.send("hello")
        self.wait(self.status(syncing=False))
        self.fake.fault(status=403, path="/events", times=50)
        self.assertEqual(self.month("2025-03", "2025-04"), ([], False, True))
        self.wait(self.status(syncing=False))
        self.assertEqual(self.month("2025-03", "2025-04"), ([], False, False))
        self.assertEqual(len([each for each in self.fake.requests if each["status"] == 403]), 3)

    def test_an_old_month_is_complete_only_after_it_was_read_again(self):
        self.send("sync")
        self.send("hello")
        self.wait(self.status(syncing=False))
        reply = lambda: self.send("range", generation=1, start="2026-03-01", end="2026-04-01")

        def age():
            with Store(self.data) as store:
                store.db.execute("UPDATE coverage SET read_at = '2026-03-09T08:00:00Z'")

        def shown(answer):
            return [each["title"] for each in answer["events"]], answer["coverage"]
        old = {"complete": False, "loading": True, "read_at": "2026-03-09T09:00"}
        reply()
        self.wait(self.status(syncing=False))
        self.assertTrue(reply()["coverage"]["complete"])
        for status in (None, 403):
            with self.subTest(status=status):
                age()
                self.fake.fault(status=status, path="/events", delay=0.3, times=3)
                self.assertEqual(shown(reply()), (["Lunch with Lea"], old))
                self.wait(self.status(syncing=False))
                titles, coverage = shown(reply())
                self.assertEqual((titles, coverage["complete"], coverage["loading"]), (["Lunch with Lea"], status is None, False))
                self.assertEqual(coverage["read_at"] == old["read_at"], status is not None)
        # In the pause after a failure nothing is read, and the notice stays.
        self.fake.requests.clear()
        self.assertEqual(shown(reply()), (["Lunch with Lea"], {**old, "loading": False}))
        self.assertEqual(self.fake.requests, [])

    def test_a_save_is_sent_at_once_while_the_window_stays_usable(self):
        self.send("sync")
        self.send("hello")
        self.wait(self.status(syncing=False))
        self.fake.fault(method="POST", delay=1.5)
        self.assertTrue(self.send("save_event", operation_id="a" * 32, key=None, scope="event", calendar=model.key(ANNA, "home"),
                                  fields=EditTest.FIELDS, seen=None)["ok"])
        deadline = time.monotonic() + 10
        while not self.fake.writes and time.monotonic() < deadline:
            time.sleep(0.01)
        began = time.monotonic()
        self.assertIn("Hike", self.month()[0])
        self.send("accounts")
        self.assertLess(time.monotonic() - began, 1)
        self.assertIsNone(self.fake.writes[0]["status"])
        self.wait(self.status(syncing=False, waiting=0))
        shown = next(each for each in self.send("range", generation=1, start="2026-03-12", end="2026-03-13")["events"])
        self.assertEqual((shown["title"], shown["edit"], len(self.fake.writes)), ("Hike", None, 1))

    def test_the_end_does_not_wait_for_a_request(self):
        for how in ("end of the input", "signal"):
            with self.subTest(how=how):
                if how == "signal":
                    self.start()
                self.send("hello")
                write_state(self.state, [account("account_1")], delay=20)
                for number in range(100, 106):
                    self.process.stdin.write(json.dumps({"id": number, "request": "accounts"}).encode() + b"\n")
                self.process.stdin.flush()
                deadline = time.monotonic() + 10
                while not (children := self.children()) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(children)
                began = time.monotonic()
                if how == "signal":
                    self.process.terminate()
                    self.process.wait(10)
                self.end()
                self.assertLess(time.monotonic() - began, 3)
                while any(map(self.running, children)) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual([each for each in children if self.running(each)], [])

    def test_the_end_does_not_wait_for_a_window_that_stopped_reading(self):
        # The process of setUp has a reader, so this one is started without.
        self.end()
        for how in ("end of the input", "signal"):
            with self.subTest(how=how):
                write_state(self.state, [account("account_1")], delay=20)
                self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    self.process.stdin.write(b'{"id": 1, "request": "accounts"}\n')
                    self.process.stdin.write(b'{"id": 2, "request": "hello"}\n' * 2000)
                    self.process.stdin.flush()
                    self.process.stdout.read(1)
                    deadline = time.monotonic() + 10
                    while not (children := self.children()) and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(children)
                    time.sleep(0.5)
                    began = time.monotonic()
                    if how == "signal":
                        self.process.terminate()
                    else:
                        self.process.stdin.close()
                    self.assertEqual(self.process.wait(10), 0)
                    self.assertLess(time.monotonic() - began, 3)
                    while any(map(self.running, children)) and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertEqual([each for each in children if self.running(each)], [])
                    self.assertEqual(self.process.stderr.read(), b"")
                finally:
                    self.process.kill()
                    for stream in (self.process.stdout, self.process.stderr):
                        stream.close()

    def children(self):
        return [int(each) for path in Path(f"/proc/{self.process.pid}/task").glob("*/children") for each in path.read_text().split()]

    @staticmethod
    def running(process_id):
        try:
            return Path(f"/proc/{process_id}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    def test_requests_are_answered_during_a_slow_read_and_the_end_does_not_wait(self):
        self.send("accounts")
        self.fake.fault(delay=8, times=5)
        self.assertTrue(self.send("sync")["started"])
        deadline = time.monotonic() + 5
        while not self.fake.requests and time.monotonic() < deadline:
            time.sleep(0.02)
        began = time.monotonic()
        self.send("hello")
        self.month()
        self.assertFalse(self.send("sync")["started"])
        self.assertLess(time.monotonic() - began, 3)
        self.assertLess(self.end(), 4)
        self.assertEqual((self.process.returncode, self.log), (0, b""))
        with ReadLock(self.data):
            pass

    def test_changes_by_another_process_are_noticed(self):
        self.send("sync")
        self.send("hello")
        self.wait(self.status(syncing=False))
        # Asking for the accounts writes to the database, but nothing to show has changed.
        self.send("accounts")
        with self.assertRaises(queue.Empty):
            self.wait(lambda message: "event" in message, 2.5)
        with Store(self.data) as store:
            store.record_sync(ANNA, "offline")
        self.wait(self.changed("accounts"))
        self.wait(self.status(offline=True))

    def test_offline_only_when_no_account_has_an_answer(self):
        with Store(self.data) as store:
            store.apply_accounts([{"goa_id": name, "provider": "google", "identity": f"{name}@example.com", "label": name,
                                   "attention": False, "calendar_on": True} for name in ("one", "two", "three")])
            one, two, _ = [each["id"] for each in store.accounts()]
            offline = lambda: self.helper.status(store)["offline"]
            self.assertFalse(offline())
            store.record_sync(one, "offline")
            # The other accounts were never tried.
            self.assertTrue(offline())
            for problem, answered, expected in (("no_access", True, False), ("offline", False, True), ("sign_in_needed", False, True),
                                                ("sign_in_needed", True, False), ("provider_error", True, False), (None, True, False)):
                store.record_sync(two, problem, answered)
                self.assertEqual(offline(), expected, (problem, answered))

    def test_nothing_private_is_stored_or_logged(self):
        self.fake.fault(status=403, path="/calendars/club")
        self.send("sync")
        self.send("hello")
        self.wait(self.status(syncing=False))
        self.end()
        self.assertIn(b"no_access 403", self.log)
        for private in (b"Lunch", b"example.com", b"marker-", b"127.0.0.1", b"club"):
            self.assertNotIn(private, self.log)
        for path in self.data.iterdir():
            self.assertNotIn(b"marker-", path.read_bytes())
        self.assertNotIn("marker-", json.dumps(self.seen))
        self.assertNotIn("marker-", Path(f"{self.state}.calls").read_text())


class ProcessTest(HelperCase):
    def run_helper(self, lines):
        """Run the real program with a busctl of our own on the search path."""
        programs = self.root / "bin"
        programs.mkdir(exist_ok=True)
        shutil.copy(FAKE, programs / "busctl")
        environment = dict(os.environ, PATH=f"{programs}:{os.environ['PATH']}")
        environment.pop("APPDIR", None)
        return subprocess.run([sys.executable, "-u", str(ROOT / "quickshell/calendar/helper.py")], env=environment,
                              input=b"\n".join(lines) + b"\n", capture_output=True, timeout=30)

    def test_bad_lines_do_not_end_the_process(self):
        result = self.run_helper([b"nonsense", b'{"x": "' + b"a" * 2_500_000 + b'"}', b'{"id": 7, "request": "dance"}',
                                  b'{"id": 8, "request": "hello"}'])
        replies = [each for each in map(json.loads, result.stdout.splitlines()) if "reply" in each]
        self.assertEqual(sorted((str(each["reply"]), each["ok"]) for each in replies),
                         [("7", False), ("8", True), ("None", False), ("None", False)])
        self.assertEqual((result.returncode, result.stderr), (0, b""))

    def test_secrets_are_stored_and_shown_nowhere(self):
        result = self.run_helper([b'{"id": 1, "request": "accounts"}', b'{"id": 2, "request": "calendars"}',
                                  b'{"id": 3, "request": "settings"}'])
        self.assertIn(b"anna@example.com", result.stdout)
        settings = next(each for each in map(json.loads, result.stdout.splitlines()) if each.get("reply") == 3)
        self.run_helper([json.dumps({"id": 4, "request": "save_settings", "settings": settings["settings"],
                                     "revision": settings["revision"]}).encode()])
        files = [path for folder in ("data", "config") for path in (self.root / folder).rglob("*") if path.is_file()]
        self.assertTrue({"calendar.sqlite3", "config.toml"} <= {path.name for path in files})
        places = [result.stdout, result.stderr, Path(f"{self.state}.calls").read_bytes(), *(path.read_bytes() for path in files)]
        for place in places:
            self.assertNotIn(CLIENT_SECRET.encode(), place)
            self.assertNotIn(b"marker-token", place)


if __name__ == "__main__":
    unittest.main()
