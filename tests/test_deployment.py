"""Installation in a temporary home with a fake systemctl."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from outside import OutsideCase, ROOT, Store, new_event
import config
import deployment
from locks import Busy, WindowLock
from deployment import REMINDERS, SYNC, TIMER, DeploymentError, install_app, uninstall_and_purge, uninstall_app

FAKE_SYSTEMCTL = """import json, sys
from pathlib import Path
folder = Path(__file__).parent
with open(folder / "calls", "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if (folder / "broken").exists():
    sys.exit("no user session")
"""


class DeploymentCase(OutsideCase):
    def setUp(self):
        super().setUp()
        self.program("systemctl", FAKE_SYSTEMCTL)
        self.command = self.home / ".local/bin/quickshell-calendar"
        self.app = self.folder / "app"

    def calls(self):
        """What systemctl was asked since the last call, without --user."""
        path = self.home / "bin/calls"
        lines = path.read_text().splitlines() if path.exists() else []
        path.unlink(missing_ok=True)
        calls = [json.loads(line) for line in lines]
        self.assertTrue(all(call[0] == "--user" for call in calls))
        return [" ".join(call[1:]) for call in calls]

    def files(self):
        return {str(path.relative_to(self.home)) for path in self.home.rglob("*")
                if path.is_file() and path.relative_to(self.home).parts[0] != "bin"}

    def add_edit(self):
        self.seed()
        self.create(1, new_event("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z"))


class InstallTest(DeploymentCase):
    def test_install_update_and_uninstall(self):
        self.assertEqual(install_app(), [])
        self.assertEqual(self.calls(), ["daemon-reload", f"enable {TIMER}", f"restart {TIMER}",
                                        f"enable {REMINDERS}", f"restart {REMINDERS}"])
        version = subprocess.run([self.command, "--version"], capture_output=True, text=True, timeout=20)
        self.assertEqual((version.stdout, version.stderr), ("0.1.0\n", ""))
        # The installed program has everything the source folder has.
        source = {path.name for path in (ROOT / "quickshell/calendar").iterdir() if path.is_file()}
        self.assertEqual({path.name for path in self.app.iterdir() if path.is_file()} - {".quickshell-calendar"}, source)

        (self.app / "from_an_old_version.py").touch()
        self.seed()
        config.save(config.Settings(), config.load()[1])
        self.assertEqual(install_app(), [])
        self.assertFalse((self.app / "from_an_old_version.py").exists())
        self.assertEqual(list(self.folder.glob(".app-*")), [])
        self.calls()

        self.assertEqual(uninstall_app(), [])
        self.assertEqual(self.calls(), [f"disable --now {SYNC} {TIMER} {REMINDERS}", "daemon-reload"])
        self.assertEqual({Path(name).name for name in self.files()} - {"calendar.sqlite3-wal", "calendar.sqlite3-shm"},
                         {"calendar.sqlite3", "config.toml", ".config.lock"})

    def test_the_timer_follows_the_setting(self):
        config.save(config.Settings(background_sync=False), config.load()[1])
        install_app()
        self.assertIn(f"disable --now {TIMER}", self.calls())

    def test_without_systemd_the_window_is_still_installed(self):
        (self.home / "bin/broken").touch()
        problem, = install_app()
        self.assertIn("no user session", problem)
        # systemd may look elsewhere when a folder was set only in the shell.
        self.assertIn(str(self.home / "config/systemd/user"), problem)
        self.assertTrue(self.command.exists())

    def test_uninstall_can_be_repeated_when_the_services_did_not_stop(self):
        install_app()
        before = self.files()
        (self.home / "bin/broken").touch()
        for remove in (uninstall_app, uninstall_and_purge):
            with self.assertRaisesRegex(DeploymentError, "Nothing was removed.*no user session"):
                remove()
            self.assertEqual(before - self.files(), set())
        (self.home / "bin/broken").unlink()
        self.assertEqual(uninstall_app(), [])
        self.assertFalse(self.command.exists())

    def test_uninstall_goes_on_without_systemctl(self):
        install_app()
        (self.home / "bin/systemctl").unlink()
        self.assertIn("systemctl is missing", uninstall_app()[0])
        self.assertEqual(self.files(), set())

    def test_files_of_others_are_never_replaced(self):
        data, config_home = self.home / "data", self.home / "config"
        places = [self.command, data / "applications/quickshell-calendar.desktop", config_home / "systemd/user" / TIMER, self.folder / ".installed",
                  data / "icons/hicolor/scalable/apps/quickshell-calendar.svg", self.app]
        for path in places:
            for kind in ("file", "link"):
                with self.subTest(path=path.name, kind=kind):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    other = self.home / "other"
                    other.write_text("mine")
                    path.symlink_to(other) if kind == "link" else path.write_text("mine")
                    before = self.files()
                    with self.assertRaisesRegex(DeploymentError, "belongs to something else"):
                        install_app()
                    self.assertEqual((self.files(), path.read_text(), self.calls()), (before, "mine", []))
                    path.unlink()

    def test_folders_of_others_are_never_removed(self):
        backup = self.folder / ".app-my-backup/note"
        backup.parent.mkdir(parents=True)
        backup.write_text("mine")
        install_app()
        shutil.rmtree(self.app)
        self.app.mkdir()
        (self.app / "note").write_text("mine")
        with self.assertRaisesRegex(DeploymentError, "belongs to something else"):
            install_app()
        problem, = uninstall_app()
        self.assertIn(str(self.app), problem)
        self.assertEqual((backup.read_text(), (self.app / "note").read_text()), ("mine", "mine"))
        self.assertFalse(self.command.exists())

    def test_leftovers_of_an_interrupted_install_are_removed(self):
        with patch.object(deployment.shutil, "copy2", side_effect=KeyboardInterrupt), \
                patch.object(deployment, "_remove_staging"), self.assertRaises(KeyboardInterrupt):
            install_app()
        self.assertEqual(len(list(self.folder.glob(".app-*"))), 1)
        install_app()
        self.assertEqual(list(self.folder.glob(".app-*")), [])

    def test_an_interrupted_removal_can_be_finished(self):
        install_app()

        def interrupted(folder):
            # The worst order: the marker of the folder goes first.
            (Path(folder) / deployment.FOLDER_MARKER).unlink()
            raise KeyboardInterrupt
        with patch.object(deployment.shutil, "rmtree", interrupted), self.assertRaises(KeyboardInterrupt):
            uninstall_app()
        self.assertEqual(len(list(self.folder.glob(".app-*"))), 1)
        uninstall_app()
        self.assertEqual(list(self.folder.glob(".app-*")), [])

    def test_uninstall_leaves_files_that_were_replaced_since(self):
        install_app()
        self.command.write_text("mine")
        deployment.icon_path().write_text("mine")
        uninstall_app()
        self.assertEqual((self.command.read_text(), deployment.icon_path().read_text()), ("mine", "mine"))
        with self.assertRaisesRegex(DeploymentError, "no installation"):
            uninstall_app()

    def test_an_interrupted_update_with_a_new_icon_can_be_repeated(self):
        source = self.home / "source"
        shutil.copytree(ROOT / "quickshell/calendar", source, ignore=shutil.ignore_patterns("__pycache__"))
        install_app()
        (source / "icon.svg").write_text("<svg/>")
        with patch.object(deployment, "__file__", str(source / "deployment.py")):
            with patch.object(deployment, "_install_program", side_effect=OSError), self.assertRaises(OSError):
                install_app()
            install_app()
        self.assertEqual(deployment.icon_path().read_text(), "<svg/>")

    def test_a_bundle_is_unpacked_once_and_runs_from_there(self):
        bundle = self.home / "mount"
        (bundle / "usr/lib").mkdir(parents=True)
        (bundle / "usr/lib/libdemo.so").symlink_to("libdemo.so.1")
        (bundle / "AppRun").write_text('#!/bin/sh\necho "$0 $@"\n')
        (bundle / "AppRun").chmod(0o755)
        with patch.dict(os.environ, APPDIR=str(bundle), QUICKSHELL_CALENDAR_HOST_PATH=os.environ["PATH"]):
            install_app()
        shutil.rmtree(bundle)
        self.assertTrue((self.app / "usr/lib/libdemo.so").is_symlink())
        run = subprocess.run([self.command, "--sync"], capture_output=True, text=True, timeout=20)
        self.assertEqual(run.stdout, f"{self.app}/AppRun --sync\n")
        # The installed program can install itself again.
        with patch.dict(os.environ, APPDIR=str(self.app), QUICKSHELL_CALENDAR_HOST_PATH=os.environ["PATH"]):
            install_app()
        self.assertTrue((self.app / "AppRun").exists())


class PurgeTest(DeploymentCase):
    def test_purge_refuses_while_edits_wait(self):
        install_app()
        self.add_edit()
        self.calls()
        before = self.files()
        with self.assertRaisesRegex(DeploymentError, "Unsent edits: 1"):
            uninstall_and_purge()
        with Store(self.folder) as store:
            self.assertEqual(len(store.edits()), 1)
        self.assertEqual((self.calls(), before - self.files()), ([], set()))
        self.assertEqual(uninstall_and_purge(force=True), [])
        self.assertFalse(self.folder.exists())

    def test_purge_refuses_when_the_database_cannot_tell(self):
        install_app()
        (self.folder / "calendar.sqlite3").write_text("broken " * 500)
        with self.assertRaisesRegex(DeploymentError, "not known"):
            uninstall_and_purge()
        self.assertTrue(self.command.exists())

    def test_purge_refuses_while_a_window_is_open(self):
        install_app()
        self.seed()
        self.calls()
        helper = subprocess.Popen([sys.executable, str(ROOT / "quickshell/calendar/helper.py")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(helper.stdout.close)
        self.addCleanup(helper.wait, timeout=10)
        self.addCleanup(helper.kill)
        helper.stdin.write(b'{"id": 1, "request": "settings"}\n')
        helper.stdin.flush()
        self.assertIn(b'"reply":1', helper.stdout.readline())
        for force in (False, True):
            with self.assertRaisesRegex(DeploymentError, "Close the calendar"):
                uninstall_and_purge(force)
        self.assertEqual(self.calls(), [])
        self.assertTrue((self.folder / "calendar.sqlite3").exists())
        helper.stdin.close()
        helper.wait(timeout=10)
        self.assertEqual(uninstall_and_purge(), [])
        self.assertFalse(self.folder.exists())

    def test_no_window_can_start_until_the_files_are_gone(self):
        install_app()
        self.seed()
        unlink, tried = Path.unlink, []

        def unlink_with_a_window(path, **options):
            if path.name == "calendar.sqlite3":
                with self.assertRaises(Busy):
                    WindowLock(self.folder, shared=True).__enter__()
                tried.append(path)
            unlink(path, **options)
        with patch.object(Path, "unlink", unlink_with_a_window):
            uninstall_and_purge()
        self.assertEqual(len(tried), 1)

    def test_purge_after_an_earlier_uninstall_keeps_unknown_files(self):
        install_app()
        self.seed()
        uninstall_app()
        (self.folder / "note.txt").write_text("mine")
        problem, = uninstall_and_purge()
        self.assertIn("Other files", problem)
        self.assertEqual([path.name for path in self.folder.iterdir()], ["note.txt"])


class SampleTest(DeploymentCase):
    def test_systemd_samples_are_the_installed_units(self):
        with patch.dict(os.environ):
            del os.environ["XDG_CONFIG_HOME"], os.environ["XDG_DATA_HOME"]
            for name, text in deployment.units().items():
                self.assertEqual((ROOT / "systemd" / name).read_text(), text)

    def test_other_folders_reach_the_units(self):
        with patch.dict(os.environ, XDG_DATA_HOME='/data/50% "x"'):
            self.assertIn('Environment="XDG_DATA_HOME=/data/50%% \\"x\\""\n', deployment.units()[SYNC])

    @unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd-analyze")
    def test_systemd_accepts_the_units(self):
        install_app()
        folder = self.home / "config/systemd/user"
        with patch.dict(os.environ, PATH=os.defpath, XDG_RUNTIME_DIR=str(self.home), SYSTEMD_UNIT_PATH=f"{folder}:/usr/lib/systemd/user"):
            result = subprocess.run(["systemd-analyze", "--user", "--man=no", "--generators=no", "--recursive-errors=no", "verify", *map(str, folder.iterdir())],
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "needs desktop-file-validate")
    def test_desktop_entries_are_valid(self):
        install_app()
        for path in (ROOT / "desktop/quickshell-calendar.desktop", deployment.entry_path()):
            result = subprocess.run([shutil.which("desktop-file-validate", path=os.defpath), path], capture_output=True, text=True, timeout=10)
            self.assertEqual((result.returncode, result.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
