import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import tomllib
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_busctl import CLIENT_SECRET, account, write_state
from fake_provider import FakeProvider
from outside import ANNA_ID, OutsideCase, ROOT, Store, new_event
from goa import Goa
from locks import ReadLock
import launcher
from reminders import Desktop
from store import prepare_folder

LAUNCHER = str(ROOT / "quickshell/calendar/launcher.py")


class LauncherCase(OutsideCase):
    def run_launcher(self, *arguments):
        return subprocess.run([sys.executable, LAUNCHER, *arguments], capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL)

    def fake_goa(self, *accounts, **more):
        state = self.home / "goa.json"
        (self.home / "bin").mkdir(exist_ok=True)
        (self.home / "bin/python3").symlink_to(sys.executable)
        write_state(state, accounts, **more)
        os.environ["FAKE_BUSCTL_STATE"] = str(state)
        return Goa(str(ROOT / "tests/fake_busctl.py"))


class OptionTest(LauncherCase):
    def test_windows_open_in_their_own_mode(self):
        self.program("qs", "import json, sys; print(json.dumps(sys.argv[1:]))")
        for arguments, name in (([], "window.qml"), (["--scratchpad"], "shell.qml")):
            with self.subTest(name):
                result = self.run_launcher(*arguments)
                self.assertEqual(json.loads(result.stdout), ["-n", "-p", str(ROOT / "quickshell/calendar" / name)])

    def test_a_missing_quickshell_is_explained(self):
        result = self.run_launcher()
        self.assertEqual((result.returncode, result.stderr),
                         (1, "Quickshell Calendar: Quickshell is missing. Use the AppImage or install Quickshell first.\n"))

    def test_the_scratchpad_is_hidden_without_the_bundle(self):
        self.program("pypr", "import os, sys; print(sys.argv[1:], 'LD_LIBRARY_PATH' in os.environ)")
        with patch.dict(os.environ, APPDIR="/absent", LD_LIBRARY_PATH="/absent/lib", QUICKSHELL_CALENDAR_HOST_PATH=os.environ["PATH"]):
            self.assertEqual(self.run_launcher("--hide-scratchpad").stdout, "['hide', 'calendar'] False\n")

    def test_deleting_options_need_each_other(self):
        for arguments in (["--purge-data"], ["--uninstall", "--force"], ["--sync", "--purge-data"], ["--install", "--uninstall"]):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_launcher(*arguments).returncode, 2)

    def test_uninstall_warns_about_waiting_edits(self):
        self.program("systemctl", "")
        self.assertEqual(self.run_launcher("--install").returncode, 0)
        self.seed()
        self.create(1, new_event("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z", "marker-title"))
        refused = self.run_launcher("--uninstall", "--purge-data")
        self.assertEqual((refused.returncode, "--force" in refused.stderr), (1, True))
        result = self.run_launcher("--uninstall")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Unsent edits: 1", result.stderr)
        with Store(self.folder) as store:
            self.assertEqual(len(store.edits()), 1)


    def test_uninstall_counts_edits_of_an_earlier_version_or_says_it_cannot(self):
        self.program("systemctl", "")
        for prepare, note in (("DROP TABLE reminded; PRAGMA user_version = 1", "Unsent edits: 1."),
                              ("PRAGMA user_version = 99", "It is not known whether edits are waiting.")):
            with self.subTest(note):
                self.assertEqual(self.run_launcher("--install").returncode, 0)
                if not (self.folder / "calendar.sqlite3").exists():
                    self.seed()
                    self.create(1, new_event("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z"))
                with contextlib.closing(sqlite3.connect(self.folder / "calendar.sqlite3")) as database:
                    database.executescript(prepare)
                result = self.run_launcher("--uninstall")
                self.assertEqual(result.returncode, 0)
                self.assertIn(note, result.stderr)


class SyncTest(LauncherCase):
    def test_one_pass_reads_and_a_second_one_ends_at_once(self):
        fake = self.enterContext(FakeProvider())
        fake.add_calendar("google", "home", "Home", main=True)
        goa = self.fake_goa(account("account_1"))
        addresses = {"google": fake.google, "ms_graph": fake.microsoft}
        with ReadLock(prepare_folder(self.folder)):
            launcher.sync_once(self.folder, goa, addresses)
        self.assertEqual(fake.requests, [])
        launcher.sync_once(self.folder, goa, addresses)
        with Store(self.folder) as store:
            self.assertEqual([(each["name"], each["state"]) for each in store.calendars()], [("Home", "active")])
            self.assertIsNotNone(store.accounts()[0]["synced_at"])
        self.assertEqual(fake.writes, [])
        with ReadLock(self.folder) as lock:
            self.assertTrue(lock.held)


class DiagnoseTest(LauncherCase):
    def report(self, goa):
        return launcher.diagnose(self.folder, goa, Desktop())

    def test_an_empty_system(self):
        report = self.report(self.fake_goa(available=False))
        self.assertEqual(report["database"], {"state": "missing"})
        self.assertEqual(report["online_accounts"], {"reachable": False})
        self.assertEqual(report["notifications"], "busctl is missing")
        self.assertEqual(report["sync_timer"], {"enabled": "unknown", "active": "unknown"})
        self.assertFalse(any(report["programs"].values()))
        self.assertFalse(self.folder.exists())

    def test_a_used_system_without_personal_data(self):
        self.program("systemctl", "import sys; print({'is-enabled': 'enabled', 'is-active': 'inactive'}[sys.argv[2]]); sys.exit(3)")
        self.seed()
        self.create(1, new_event("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z", "marker-title"))
        with Store(self.folder) as store:
            store.record_sync(ANNA_ID, "offline")
        report = self.report(self.fake_goa(account("account_1")))
        self.assertEqual(report["online_accounts"], {"reachable": True, "accounts": 1})
        self.assertEqual(report["sync_timer"], {"enabled": "enabled", "active": "inactive"})
        self.assertEqual(report["database"]["edits"]["waiting"], 1)
        self.assertEqual(report["database"]["accounts"][0]["problem"], "offline")
        text = json.dumps(report)
        for secret in ("marker", CLIENT_SECRET, "example.com", "Anna", "Home", str(self.home), ANNA_ID, "account_1"):
            self.assertNotIn(secret, text)

    def test_a_broken_database_fails_the_check(self):
        self.folder.mkdir(parents=True)
        (self.folder / "calendar.sqlite3").write_text("marker " * 500)
        result = self.run_launcher("--diagnose")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["database"], {"state": "unusable", "error": "DatabaseError"})


class SampleTest(OutsideCase):
    def test_waybar_starts_the_program_in_any_home(self):
        module = json.loads((ROOT / "waybar/config.jsonc").read_text())["custom/calendar"]
        home = self.home / "my $HOME 50% x"
        program = home / ".local/bin/quickshell-calendar"
        program.parent.mkdir(parents=True)
        program.write_text('#!/bin/sh\necho "$@"\n')
        program.chmod(0o755)
        result = subprocess.run(["/bin/sh", "-c", module["exec"]], env={"HOME": str(home)}, capture_output=True, text=True, timeout=10)
        self.assertEqual((result.stdout, result.stderr), ("--waybar\n", ""))

    def test_the_readme_shows_the_samples(self):
        text = (ROOT / "README.md").read_text()
        blocks = [textwrap.dedent(body).strip() for body in re.findall(r"^ *```\w+\n(.*?)^ *```$", text, re.S | re.M)]
        for name in ("waybar/calendar.css", "waybar/calendar_menu.xml", "pypr/config.toml", "hypr/calendar.lua"):
            self.assertIn((ROOT / name).read_text().strip(), blocks, name)
        module, menu = (next(block for block in blocks if block.startswith(start)) for start in ('"custom/calendar"', '"menu"'))
        shown = {**json.loads("{" + module.rstrip(",") + "}")["custom/calendar"], **json.loads("{" + menu + "}")}
        # Without Pyprland, these two open the program itself.
        program = "$HOME/.local/bin/quickshell-calendar"
        self.assertEqual((shown["on-click"], shown["menu-actions"]["calendar"]), (program, program))
        shown["on-click"] = shown["menu-actions"]["calendar"] = "pypr toggle calendar"
        self.assertEqual(shown, json.loads((ROOT / "waybar/config.jsonc").read_text())["custom/calendar"])

    def test_waybar(self):
        module = json.loads((ROOT / "waybar/config.jsonc").read_text())["custom/calendar"]
        self.assertEqual((module["exec"], module["return-type"]), ('"$HOME/.local/bin/quickshell-calendar" --waybar', "json"))
        # Escaping would show the markup of the timeline as text.
        self.assertFalse(module.get("escape", False))
        items = {item.get("id"): item.findtext("property") for item in
                 ET.parse(ROOT / "waybar/calendar_menu.xml").iter("object") if item.get("class") == "GtkMenuItem"}
        self.assertEqual(items, {"calendar": "Calendar", "timer": "Timer", "timestop": "Timestop"})
        self.assertEqual(module["menu-actions"].keys(), items.keys())
        for command in (module["on-click"], *module["menu-actions"].values()):
            subprocess.run(["/bin/sh", "-n", "-c", command], check=True, timeout=10)

    def test_scratchpad_and_window_rules_name_the_classes_of_the_windows(self):
        pad = tomllib.loads((ROOT / "pypr/config.toml").read_text())["scratchpads"]["calendar"]
        self.assertIn("--scratchpad", pad["command"])
        rules = (ROOT / "hypr/calendar.lua").read_text()
        entry = (ROOT / "desktop/quickshell-calendar.desktop").read_text()
        for name, places in (("shell.qml", (f'"{pad["class"]}"',)), ("window.qml", ())):
            app_id = (ROOT / "quickshell/calendar" / name).read_text().splitlines()[0].rsplit(" ", 1)[1]
            for place in (rules, *places):
                self.assertIn(f'"{app_id}"', place)
        self.assertIn(f"StartupWMClass={app_id}\n", entry)

    @unittest.skipUnless(shutil.which("luac"), "needs luac")
    def test_hyprland_rules_are_valid_lua(self):
        subprocess.run([shutil.which("luac", path=os.defpath), "-p", str(ROOT / "hypr/calendar.lua")], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
