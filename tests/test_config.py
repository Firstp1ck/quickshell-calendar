import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "quickshell/calendar"))
import config
from locks import Busy, FileLock


class ConfigTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.dict(os.environ, XDG_CONFIG_HOME=folder.name)
        environment.start()
        self.addCleanup(environment.stop)
        self.path = Path(folder.name) / "quickshell-calendar/config.toml"

    def test_saved_settings_are_read_back(self):
        settings, revision, problem = config.load()
        self.assertEqual((settings, problem), (config.Settings(), None))
        self.assertFalse(self.path.exists())
        wanted = config.Settings('quote " and \\ slash', "sunday", False, False)
        saved = config.save(wanted, revision)
        self.assertEqual(config.load(), (wanted, saved, None))
        self.assertEqual([each.name for each in self.path.parent.iterdir() if "lock" not in each.name], ["config.toml"])

    def test_a_file_without_the_reminder_setting_stays_valid(self):
        self.path.parent.mkdir()
        self.path.write_text('schema_version = 1\nfirst_weekday = "sunday"\nbackground_sync = false\n')
        settings, _, problem = config.load()
        self.assertEqual((settings, problem), (config.Settings(None, "sunday", False, True), None))

    def test_lock_file_is_private_and_bounded(self):
        revision = config.load()[1]
        mask = os.umask(0o022)
        self.addCleanup(os.umask, mask)
        config.save(config.Settings(), revision)
        lock = self.path.parent / ".config.lock"
        self.assertEqual(lock.stat().st_mode & 0o777, 0o600)
        with patch.object(config, "LOCK_SECONDS", 0.1), FileLock(lock), self.assertRaises(Busy):
            config.save(config.Settings(), config.load()[1])

    def test_save_refuses_a_file_that_changed(self):
        revision = config.load()[1]
        config.save(config.Settings(first_weekday="sunday"), revision)
        before = self.path.read_bytes()
        with self.assertRaises(config.ConfigChanged):
            config.save(config.Settings(), revision)
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_broken_file_is_reported_and_kept(self):
        self.path.parent.mkdir()
        for text in ("not toml [", "schema_version = 2\n", 'schema_version = 1\nfirst_weekday = "friday"\nbackground_sync = true\n',
                     'schema_version = 1\nfirst_weekday = "monday"\nbackground_sync = 1\n'):
            with self.subTest(text=text):
                self.path.write_text(text)
                settings, _, problem = config.load()
                self.assertEqual(settings, config.Settings())
                self.assertEqual(problem["code"], "settings_broken")
                self.assertEqual(self.path.read_text(), text)

    def test_wrong_values_are_refused(self):
        good = config.Settings().as_dict()
        for change in ({"first_weekday": "friday"}, {"background_sync": "yes"}, {"reminders": 0}, {"default_calendar": 3}, {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(config.ConfigError):
                config.from_dict({**good, **change})


if __name__ == "__main__":
    unittest.main()
