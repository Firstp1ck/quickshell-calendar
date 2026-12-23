import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_busctl import CLIENT_SECRET, account, write_state
from goa import Goa
from helper import Helper
from locks import AccountsLock, SendLock
import model
from store import Store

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
        self.output = io.BytesIO()
        self.helper = Helper(self.data, Goa(FAKE), self.output)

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
            revision = store.account_revision("account_1")
            store.replace_calendars("account_1", [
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
        self.assertEqual(self.ask("calendars")["default_calendar"], model.key("account_1", "home"))
        settings = self.ask("settings")
        for name, default in (("extra", "extra"), ("club", "home")):
            settings["settings"]["default_calendar"] = model.key("account_1", name)
            settings = self.ask("save_settings", settings=settings["settings"], revision=settings["revision"])
            self.assertTrue(settings["ok"])
            self.assertEqual(self.ask("calendars")["default_calendar"], model.key("account_1", default))

    def add_events(self, months, *events):
        """Store a read of the only shown calendar."""
        home = model.key("account_1", "home")
        with Store(self.data) as store:
            for calendar in ("club", "extra"):
                store.set_calendar_visible(model.key("account_1", calendar), False)
            store.replace_months(home, months, [
                model.event(provider_event_id=title, version=starts, title=title, all_day=False, starts=starts, ends=ends, zone="UTC")
                for title, starts, ends in events], store.calendar_revision(home))

    def range(self, start, end):
        reply = self.ask("range", generation=1, start=start, end=end)
        return [each["title"] for each in reply["events"]], reply["coverage"]["complete"]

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
        home = model.key("account_1", "home")
        self.assertTrue(self.ask("set_calendar_visible", calendar=home, visible=False)["ok"])
        self.assertEqual(self.pushes, [{"event": "changed", "what": ["calendars", "events"]}])
        self.assertTrue(self.ask("set_account_enabled", account="account_1", enabled=False)["ok"])
        self.helper = Helper(self.data, Goa(FAKE), self.output)
        self.assertEqual(self.ask("accounts")["accounts"][0]["state"], "off")
        self.assertEqual({each["calendar"]: each["visible"] for each in self.ask("calendars")["calendars"]}[home], False)
        self.assertEqual(self.ask("set_calendar_visible", calendar="other", visible=False)["code"], "not_found")
        self.assertEqual(self.ask("set_account_enabled", account="other", enabled=False)["code"], "not_found")

    def test_switching_off_waits_for_a_running_send(self):
        self.add_calendars()
        with patch("helper.SEND_LOCK_SECONDS", 0.1), SendLock(self.data):
            self.assertEqual(self.ask("set_account_enabled", account="account_1", enabled=False)["code"], "busy")
        self.assertEqual(self.ask("accounts")["accounts"][0]["state"], "active")

    def test_settings_conflict(self):
        first = self.ask("settings")
        wanted = {**first["settings"], "first_weekday": "sunday"}
        self.assertTrue(self.ask("save_settings", settings=wanted, revision=first["revision"])["ok"])
        self.assertEqual(self.ask("save_settings", settings=wanted, revision=first["revision"])["code"], "settings_changed")
        self.assertEqual(self.ask("hello")["settings"], wanted)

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
        replies = [json.loads(line) for line in result.stdout.splitlines()]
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
