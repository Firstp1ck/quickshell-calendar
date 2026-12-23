import contextlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from outside import OutsideCase, ROOT, SendLock, Store, TEAM, ZONE, event, local, new_event, operation
import config
import model
from reminders import Desktop, NotificationError, remind, run

NOON = ("2026-03-10T11:00:00Z", "2026-03-10T12:00:00Z")


class FakeDesktop:
    def __init__(self):
        self.shown = []
        self.problem = None

    def markup(self):
        if self.problem:
            raise NotificationError(self.problem)
        return False

    def show(self, heading, body, markup):
        self.shown.append((heading, body))


class ReminderCase(OutsideCase):
    def setUp(self):
        super().setUp()
        self.desktop = FakeDesktop()

    def at(self, moment, zone=ZONE):
        """The notifications of one check at a local time, as titles."""
        self.desktop.shown.clear()
        remind(self.folder, self.desktop, local(moment, zone), zone)
        return [heading for heading, _ in self.desktop.shown]


    def confirm(self, repeat):
        """Send the new event of operation 1, and read the dates when it repeats."""
        with Store(self.folder) as store, SendLock(self.folder) as lock:
            store.claim(operation(1), lock)
            store.record_sent(operation(1), lock)
            store.finish(operation(1), lock, event("new", *NOON, "Hike", reminders=[10]))
        if repeat:
            self.seed(event("new_1", *NOON, "Hike", series_id="new", reminders=[10]))


class DueTest(ReminderCase):
    def test_a_reminder_appears_once_when_it_is_due(self):
        self.seed(event("e1", *NOON, location="Café\nBern", reminders=[10]))
        self.assertEqual(self.at("2026-03-10T11:49:59"), [])
        self.assertEqual(self.at("2026-03-10T11:50"), ["Lunch"])
        self.assertEqual(self.desktop.shown[0][1], "12:00\nCafé Bern")
        self.assertEqual(self.at("2026-03-10T11:51"), [])

    def test_missed_reminders_appear_until_15_minutes_after_the_start(self):
        for number, (moment, shown) in enumerate({"2026-03-10T11:59": 1, "2026-03-10T12:14": 1, "2026-03-10T12:15": 0}.items()):
            with self.subTest(moment=moment):
                self.seed(event(f"e{number}", *NOON, reminders=[30]))
                self.assertEqual(len(self.at(moment)), shown)

    def test_several_missed_times_make_one_notification(self):
        self.seed(event("e1", *NOON, reminders=[10, 30, 60]))
        self.assertEqual(self.at("2026-03-10T11:35"), ["Lunch"])
        self.assertEqual(self.at("2026-03-10T11:49"), [])
        self.assertEqual(self.at("2026-03-10T11:50"), ["Lunch"])

    def test_the_same_event_in_two_calendars_reminds_once(self):
        self.seed(event("e1", *NOON, reminders=[10]))
        self.seed(event("e1", *NOON, location="Bern", reminders=[10, 5]), calendar=TEAM)
        self.assertEqual(self.at("2026-03-10T11:50"), ["Lunch"])
        self.assertEqual(self.desktop.shown[0][1], "12:00\nBern")
        # The one that is left does not repeat it, but keeps a time of its own.
        self.seed(calendar=TEAM)
        self.assertEqual(self.at("2026-03-10T11:51"), [])
        self.seed(event("e1", *NOON, reminders=[10, 5]), calendar=TEAM)
        self.assertEqual(self.at("2026-03-10T11:55"), ["Lunch"])
        self.assertEqual(self.at("2026-03-10T11:56"), [])

    def test_a_copy_that_arrives_later_does_not_repeat_the_reminder(self):
        self.seed(event("e1", *NOON, reminders=[10]))
        self.assertEqual(self.at("2026-03-10T11:50"), ["Lunch"])
        self.seed(event("e1", *NOON, reminders=[10]), calendar=TEAM)
        self.assertEqual(self.at("2026-03-10T11:51"), [])
        self.seed()
        self.assertEqual(self.at("2026-03-10T11:52"), [])

    def test_an_open_edit_does_not_split_the_reminder(self):
        self.seed(event("e1", *NOON, reminders=[10]))
        self.seed(event("e1", *NOON, reminders=[10]), calendar=TEAM)
        self.update(1, "e1", location="Bern")
        self.assertEqual(self.at("2026-03-10T11:50"), ["Lunch"])

    def test_events_that_differ_each_remind(self):
        self.seed(event("e1", *NOON, reminders=[10]), event("e2", *NOON, reminders=[10]))
        self.seed(event("e3", *NOON, "Call", reminders=[10]), calendar=TEAM)
        self.assertEqual(sorted(self.at("2026-03-10T11:50")), ["Call", "Lunch", "Lunch"])

    def test_a_reminder_after_the_start(self):
        self.seed(event("e1", *NOON, reminders=[-60]))
        self.assertEqual(self.at("2026-03-10T12:59"), [])
        self.assertEqual(self.at("2026-03-10T13:05"), ["Lunch"])

    def test_the_latest_reminder_after_the_start_keeps_its_15_minutes(self):
        for number, (moment, shown) in enumerate({"2026-03-12T11:59": 0, "2026-03-12T12:14": 1, "2026-03-12T12:15": 0}.items()):
            with self.subTest(moment=moment):
                self.seed(event(f"e{number}", *NOON, reminders=[-2880]))
                self.assertEqual(len(self.at(moment)), shown)
        # The start is three calendar days back here.
        self.seed(event("late", "2026-03-10T22:50:00Z", "2026-03-10T23:50:00Z", reminders=[-2880]))
        self.assertEqual(self.at("2026-03-13T00:04"), ["Lunch"])

    def test_all_day_counts_from_local_midnight_also_west_of_greenwich(self):
        for zone in (ZONE, "America/Los_Angeles"):
            for minutes, early, on_time in ((360, "2026-03-09T17:59", "2026-03-09T18:00"),
                                            (-540, "2026-03-10T08:59", "2026-03-10T09:00")):
                with self.subTest(zone=zone, minutes=minutes):
                    self.seed(event(f"{zone}{minutes}", "2026-03-10", "2026-03-11", reminders=[minutes]))
                    self.assertEqual(self.at(early, zone), [])
                    self.assertEqual(self.at(on_time, zone), ["Lunch"])

    def test_minutes_are_real_minutes_across_a_clock_change(self):
        # At 02:00 on 29 March the clocks go to 03:00, so 09:00 is one hour closer to the evening before.
        self.seed(event("e1", "2026-03-29T07:00:00Z", "2026-03-29T08:00:00Z", reminders=[720]),
                  event("e2", "2026-03-29", "2026-03-30", "Trip", reminders=[-540]))
        self.assertEqual(self.at("2026-03-28T19:59"), [])
        self.assertEqual(self.at("2026-03-28T20:00"), ["Lunch"])
        self.assertEqual(self.at("2026-03-29T09:59"), [])
        self.assertEqual(self.at("2026-03-29T10:00"), ["Trip"])

    def test_the_hour_before_midnight_that_repeats(self):
        # In 2009 the clocks of Newfoundland went from 00:01 on November 1 back to 23:01 on October 31.
        self.seed(event("e1", "2009-11-01T03:00:00Z", "2009-11-01T04:00:00Z", reminders=[0]), months=("2009-10", "2009-11"))
        zone = "America/St_Johns"
        now = model.instant("2009-11-01T03:00:00Z").astimezone(model.zone_info(zone))
        remind(self.folder, self.desktop, now, zone)
        self.assertEqual(len(self.desktop.shown), 1)

    def test_four_weeks_before(self):
        self.seed(event("e1", *NOON, reminders=[40320]))
        self.assertEqual(self.at("2026-02-10T12:00"), ["Lunch"])

    def test_an_absurd_time_does_not_stop_the_others(self):
        self.seed(event("e1", *NOON, "Odd", reminders=[10 ** 15]), event("e2", *NOON, reminders=[10]))
        self.assertEqual(self.at("2026-03-10T11:50"), ["Lunch"])


class EditTest(ReminderCase):
    def test_a_moved_event_is_reminded_again(self):
        self.seed(event("e1", *NOON, reminders=[10]))
        self.assertEqual(self.at("2026-03-10T11:50"), ["Lunch"])
        self.update(1, "e1", start_time="14:00", end_time="15:00")
        self.assertEqual(self.at("2026-03-10T11:51"), [])
        self.assertEqual(self.at("2026-03-10T13:50"), ["Lunch"])

    def test_no_reminder_for_what_is_hidden_deleted_or_switched_off(self):
        for name, change in (("deleted", lambda: self.delete(1, "e1")),
                             ("deleted elsewhere", lambda: self.deleted_elsewhere(1, "e1")),
                             ("hidden", self.hide), ("switched off", self.switch_off)):
            with self.subTest(name):
                self.setUp()
                self.seed(event("e1", *NOON, reminders=[10]))
                self.create(9, new_event(*NOON, reminders=[10]))
                self.assertEqual(len(self.at("2026-03-10T10:00")), 0)
                change()
                self.assertEqual(self.at("2026-03-10T11:50"), ["Hike"] if "deleted" in name else [])

    def test_a_waiting_new_event_reminds_with_its_own_time_only(self):
        self.seed()
        self.create(1, new_event(*NOON, reminders=[10]))
        self.create(2, new_event(*NOON, title="Default", reminders=None))
        self.assertEqual(self.at("2026-03-10T11:50"), ["Hike"])

    def test_a_new_event_is_not_reminded_again_after_it_was_sent(self):
        for repeat in (None, {"every": "week", "until": None}):
            with self.subTest(repeat=repeat):
                self.setUp()
                self.seed()
                self.create(1, new_event(*NOON, reminders=[10], repeat=repeat))
                self.assertEqual(self.at("2026-03-10T11:50"), ["Hike"])
                self.confirm(repeat)
                self.assertEqual(self.at("2026-03-10T11:51"), [])

    def test_switched_off_in_the_settings(self):
        self.seed(event("e1", *NOON, reminders=[10]))
        config.save(config.Settings(reminders=False), config.load()[1])
        self.assertEqual(self.at("2026-03-10T11:50"), [])
        config.save(config.Settings(), config.load()[1])
        self.assertEqual(self.at("2026-03-10T11:51"), ["Lunch"])


class ClaimTest(ReminderCase):
    def test_two_processes_claim_a_reminder_once(self):
        self.seed(event("e1", *NOON, reminders=[10]))
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from store import Store\n"
                "with Store(sys.argv[2]) as store:\n"
                f"    event, = store.upcoming('2026-03-10', '2026-03-11', '{ZONE}')\n"
                "    unclaimed = store.unclaimed(event, [10]); print('ready', flush=True); sys.stdin.readline()\n"
                f"    print(unclaimed, bool(store.claim_reminders([(event, [10])], '{ZONE}', '2026-03-01')))\n")
        processes = [subprocess.Popen([sys.executable, "-c", code, str(ROOT / "quickshell/calendar"), str(self.folder)],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(2)]
        for process in processes:
            self.addCleanup(process.kill)
            self.assertEqual(process.stdout.readline(), "ready\n")
        # Both saw the reminder as open before either claims it.
        answers = sorted(process.communicate("\n", timeout=20)[0] for process in processes)
        self.assertEqual(answers, ["[10] False\n", "[10] True\n"])

    def between(self, change):
        """Let a change happen after the due events were read and before any is claimed."""
        def markup():
            change()
            return False
        self.desktop.markup = markup
        self.addCleanup(self.desktop.__dict__.pop, "markup", None)

    def test_a_change_after_the_scan_counts(self):
        changes = {"deleted": (lambda: self.delete(1, "e1"), []), "hidden": (self.hide, []), "switched off": (self.switch_off, []),
                   "moved": (lambda: self.update(1, "e1", start_time="14:00", end_time="15:00"), []),
                   "gone": (self.seed, []), "other time": (lambda: self.seed(event("e1", *NOON, reminders=[5])), []),
                   "renamed": (lambda: self.update(1, "e1", title="Dinner"), ["Dinner"])}
        for name, (change, shown) in changes.items():
            with self.subTest(name):
                self.setUp()
                self.seed(event("e1", *NOON, reminders=[10]))
                self.between(change)
                self.assertEqual(self.at("2026-03-10T11:50"), shown)

    def test_a_new_event_sent_after_the_scan_is_claimed_once(self):
        for repeat in (None, {"every": "week", "until": None}):
            for first in ("other", "none"):
                with self.subTest(repeat=repeat, first=first):
                    self.setUp()
                    self.seed()
                    self.create(1, new_event(*NOON, reminders=[10], repeat=repeat))
                    others = []

                    def change():
                        self.confirm(repeat)
                        if first == "other":
                            other = FakeDesktop()
                            remind(self.folder, other, local("2026-03-10T11:50"), ZONE)
                            others.extend(other.shown)
                    self.between(change)
                    self.assertEqual(len(self.at("2026-03-10T11:50")) + len(others), 1)
                    self.assertEqual(len(others), first == "other")

    def test_old_claims_are_removed(self):
        self.seed(event("e1", *NOON, reminders=[10]), event("e2", "2026-03-20T11:00:00Z", "2026-03-20T12:00:00Z", reminders=[10]))
        self.at("2026-03-10T11:50")
        self.at("2026-03-20T11:50")
        with contextlib.closing(sqlite3.connect(self.folder / "calendar.sqlite3")) as database:
            self.assertEqual(database.execute("SELECT starts FROM reminded").fetchall(), [("2026-03-20T11:00:00Z",)])

    def test_a_reminder_waits_for_the_notification_service(self):
        self.seed(event("e1", *NOON, reminders=[10]))
        self.desktop.problem = "busctl failed"
        with self.assertRaises(NotificationError):
            self.at("2026-03-10T11:50")
        self.desktop.problem = None
        self.assertEqual(self.at("2026-03-10T11:52"), ["Lunch"])

    def test_no_database_is_made(self):
        self.assertEqual(self.at("2026-03-10T11:50"), [])
        self.assertFalse(self.folder.exists())


class Ended(Exception):
    pass


class RunTest(ReminderCase):
    def rounds(self, *moments, desktop=None):
        """Run the loop at these times. Return the seconds slept and what was logged."""
        moments, slept, log = [local(each) for each in moments], [], io.StringIO()

        def sleep(seconds):
            slept.append(seconds)
            moments.pop(0)
            if not moments:
                raise Ended
        with contextlib.redirect_stderr(log), self.assertRaises(Ended):
            run(self.folder, desktop or self.desktop, lambda: moments[0], sleep)
        return slept, log.getvalue()

    def test_sleeps_to_the_next_full_minute_and_follows_a_clock_that_jumps(self):
        self.seed(event("e1", *NOON, reminders=[10]))
        slept, log = self.rounds("2026-03-10T08:00:20", "2026-03-10T11:55:30", "2026-03-10T07:00:00")
        self.assertEqual((slept, log), ([40, 30, 60], ""))
        self.assertEqual(self.desktop.shown, [("Lunch", "12:00")])

    def test_a_failure_is_logged_without_the_event_and_not_repeated(self):
        self.seed(event("e1", *NOON, "marker-title", location="marker-place", reminders=[10]))
        calls = self.home / "calls"
        self.program("busctl", """print('{"type":"as","data":[["body"]]}')""")
        self.program("notify-send", f"import sys\nopen({str(calls)!r}, 'a').write('x')\nsys.exit('marker-title')")
        _, log = self.rounds("2026-03-10T11:50:00", "2026-03-10T11:51:00", "2026-03-10T11:52:00", desktop=Desktop())
        self.assertEqual(log, "reminders not shown: notify-send failed\n")
        self.assertEqual(calls.read_text(), "x")

    def test_a_failed_notification_does_not_stop_the_others(self):
        self.seed(event("e1", "2026-03-10T10:59:30Z", NOON[1], "marker-title", reminders=[10]),
                  event("e2", "2026-03-10T10:59:31Z", NOON[1], "Second", reminders=[10]))

        class Failing(FakeDesktop):
            def show(self, heading, body, markup):
                super().show(heading, body, markup)
                if len(self.shown) == 1:
                    raise NotificationError("notify-send failed")
        desktop = Failing()
        _, log = self.rounds("2026-03-10T12:14:00", "2026-03-10T12:15:00", desktop=desktop)
        self.assertEqual([heading for heading, _ in desktop.shown], ["marker-title", "Second"])
        self.assertEqual(log, "reminders not shown: notify-send failed\n")

    def test_a_broken_database_is_logged_once_and_recovers(self):
        self.folder.mkdir(parents=True)
        path = self.folder / "calendar.sqlite3"
        path.write_text("marker-content " * 500)
        _, log = self.rounds("2026-03-10T11:50:00", "2026-03-10T11:51:00")
        self.assertEqual(log, "reminders not shown: reading the calendar failed: DatabaseError\n")
        path.unlink()
        self.seed(event("e1", *NOON, reminders=[10]))
        self.rounds("2026-03-10T11:52:00")
        self.assertEqual(len(self.desktop.shown), 1)


class DesktopTest(OutsideCase):
    def sent(self, capabilities, heading, body):
        calls = self.home / "calls"
        self.program("busctl", f"print('''{json.dumps({'type': 'as', 'data': [capabilities]})}''')")
        self.program("notify-send", f"import json, sys\njson.dump(sys.argv[1:], open({str(calls)!r}, 'w'))")
        desktop = Desktop()
        desktop.show(heading, body, desktop.markup())
        arguments = json.loads(calls.read_text())
        self.assertEqual(arguments[-3], "--")
        return arguments[-2:]

    def test_text_arrives_as_plain_text(self):
        self.assertEqual(self.sent(["body", "body-markup"], "--help <b>", "<b>A & B</b>"),
                         ["--help <b>", "&lt;b&gt;A &amp; B&lt;/b&gt;"])
        self.assertEqual(self.sent(["body"], "T", "<b>"), ["T", "<b>"])
        # notify-send turns \\n into a line break unless the backslash is doubled.
        self.assertEqual(self.sent(["body"], "T", r"C:\new"), ["T", r"C:\\new"])

    def test_missing_programs_and_a_missing_service_are_named(self):
        with self.assertRaisesRegex(NotificationError, "busctl is missing"):
            Desktop().markup()
        self.program("busctl", "import sys; sys.exit(1)")
        with self.assertRaisesRegex(NotificationError, "busctl failed"):
            Desktop().markup()
        with self.assertRaisesRegex(NotificationError, "notify-send is missing"):
            Desktop().show("T", "", False)

    def test_a_service_that_hangs_is_given_up(self):
        self.program("busctl", "import time; time.sleep(30)")
        with patch("reminders.SECONDS_PER_CALL", 0.3), self.assertRaisesRegex(NotificationError, "in time"):
            Desktop().markup()


if __name__ == "__main__":
    unittest.main()
