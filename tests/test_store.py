from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "quickshell/calendar"))
from locks import SendLock
import model
from store import ACCOUNT_COLORS, Outdated, Refused, Store, StoreError

ZONE = "Europe/Zurich"
ANNA = {"account_id": "account_1", "provider": "google", "identity": "anna@example.com", "label": "Anna",
        "attention": False, "calendar_on": True}
HOME = model.key("account_1", "home")
MARCH, APRIL = "2026-03", "2026-04"

CLAIM = """
import sys
sys.path.insert(0, sys.argv[1])
from locks import Busy, SendLock
from store import Store
with Store(sys.argv[2]) as store:
    print("ready", flush=True)
    sys.stdin.readline()
    try:
        with SendLock(sys.argv[2]) as lock:
            for operation_id in store.sendable():
                if store.claim(operation_id, lock) and store.record_sent(operation_id):
                    print("sent", flush=True)
                    sys.stdin.readline()
                    store.finish(operation_id)
            print("done", flush=True)
    except Busy:
        print("busy", flush=True)
"""


def operation(number):
    return f"{number:032x}"


def event(event_id="e1", starts="2026-03-10T09:00:00Z", ends="2026-03-10T10:00:00Z", version="1", **more):
    all_day = len(starts) == 10
    return model.event(provider_event_id=event_id, version=version, all_day=all_day, starts=starts, ends=ends,
                       **{"title": "Lunch", "zone": None if all_day else ZONE, **more})


def wanted(**changes):
    return {"title": "Hike", "location": "", "notes": "", "all_day": False, "starts": "2026-03-12T09:00:00Z",
            "ends": "2026-03-12T10:00:00Z", "zone": ZONE, "repeat": None, **changes}


class StoreCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "data/quickshell-calendar"
        self.store = Store(self.folder)
        self.addCleanup(lambda: self.store.db.close())
        self.add_account(ANNA)

    def add_account(self, *accounts):
        self.store.apply_accounts(accounts)
        for account in accounts:
            self.store.replace_calendars(account["account_id"], [
                {"provider_calendar_id": "home", "name": "Home", "writable": True, "main": True},
                {"provider_calendar_id": "team", "name": "Team", "writable": True, "main": False}])

    def read(self, month, *events, calendar=HOME):
        self.store.replace_month(calendar, month, events, self.store.writes(calendar))

    def shown(self, first="2026-03-01", end="2026-05-01"):
        events = self.store.range(first, end, ZONE)[0]
        return sorted(events, key=lambda each: each["starts"])

    def titles(self, *limits):
        return [each["title"] for each in self.shown(*limits)]

    def key(self, event_id="e1"):
        return model.key("account_1", "home", event_id)

    def find(self, event_id="e1"):
        return self.store.find(self.key(event_id))

    def entry(self, operation_id=operation(1)):
        return next((each["entry"] for each in self.store.edits() if each["entry"]["operation_id"] == operation_id), None)

    def restart(self):
        self.store.db.close()
        self.store = Store(self.folder)

    def lock(self):
        lock = SendLock(self.folder)
        lock.__enter__()
        self.addCleanup(lambda: lock.held and lock.__exit__())
        return lock

    def send(self, operation_id=operation(1)):
        """Claim an entry and record it as sent, as the sender does right before its request."""
        with SendLock(self.folder) as lock:
            self.assertIsNotNone(self.store.claim(operation_id, lock))
        return self.store.record_sent(operation_id)

    def refused(self, code, function, *arguments):
        with self.assertRaises(Refused) as caught:
            function(*arguments)
        self.assertEqual(caught.exception.code, code)


class FileTest(StoreCase):
    def test_modes_under_a_loose_umask(self):
        code = ("import os, sys; os.umask(0o022); sys.path.insert(0, sys.argv[1]); from store import Store\n"
                "store = Store(sys.argv[2]); store.apply_accounts([])\n"
                "print([oct(os.stat(os.path.join(sys.argv[2], n)).st_mode & 0o777) for n in ('', *sorted(os.listdir(sys.argv[2])))])")
        for folder in (self.folder.parent / "new/quickshell-calendar", self.folder.parent / "loose"):
            if folder.name == "loose":
                folder.mkdir(mode=0o755)
            result = subprocess.run([sys.executable, "-c", code, str(ROOT / "quickshell/calendar"), str(folder)],
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.stdout.strip(), str(["0o700", "0o600", "0o600", "0o600"]), result.stderr)

    def test_newer_database_is_left_alone(self):
        self.store.db.execute("PRAGMA user_version = 99")
        with self.assertRaises(StoreError):
            Store(self.folder)
        self.assertEqual(self.store.db.execute("PRAGMA user_version").fetchone()[0], 99)

    def test_many_processes_can_open_a_new_database(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); from store import Store; Store(sys.argv[2]).apply_accounts([])"
        folder = self.folder.parent / "shared"
        processes = [subprocess.Popen([sys.executable, "-c", code, str(ROOT / "quickshell/calendar"), str(folder)],
                                      stderr=subprocess.PIPE, text=True) for _ in range(8)]
        for process in processes:
            self.assertEqual(process.communicate(timeout=30)[1], "")

    def test_wrong_rows_are_refused_by_the_schema(self):
        self.read(MARCH, event())
        for column, value in (("starts", "2026-03-10"), ("all_day", 1), ("ends", "2026-03-10T08:00:00Z")):
            with self.subTest(column=column), self.assertRaises(sqlite3.IntegrityError):
                self.store.db.execute(f"UPDATE event SET {column} = ?", (value,))
        self.store.queue_create(operation(1), HOME, wanted())
        for column, value in (("state", "lost"), ("scope", "all"), ("operation", "move"), ("target", None)):
            with self.subTest(column=column), self.assertRaises(sqlite3.IntegrityError):
                self.store.db.execute(f"UPDATE outbox SET {column} = ?", (value,))


class AccountTest(StoreCase):
    def other(self, number, **changes):
        return {**ANNA, "account_id": f"account_{number}", "identity": f"{number}@example.com", **changes}

    def colors(self):
        return {each["id"]: each["color"] for each in self.store.accounts()}

    def test_white_text_is_readable_on_every_color(self):
        def light(channel):
            value = int(channel, 16) / 255
            return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        self.assertEqual(len(set(ACCOUNT_COLORS)), 8)
        for color in ACCOUNT_COLORS:
            red, green, blue = (light(color[at:at + 2]) for at in (1, 3, 5))
            with self.subTest(color=color):
                self.assertGreaterEqual(1.05 / (0.2126 * red + 0.7152 * green + 0.0722 * blue + 0.05), 4.5)

    def test_colors_are_distinct_then_repeat_and_stay(self):
        accounts = [ANNA, *(self.other(number) for number in range(2, 11))]
        for count in range(1, 11):
            self.store.apply_accounts(accounts[:count])
        colors = self.colors()
        self.assertEqual([colors[each["account_id"]] for each in accounts], [*ACCOUNT_COLORS, *ACCOUNT_COLORS[:2]])
        self.restart()
        self.store.apply_accounts(accounts)
        self.assertEqual(self.colors(), colors)

    def test_added_again_account_keeps_its_color(self):
        second = self.other(2)
        self.store.apply_accounts([ANNA, second])
        color = self.colors()["account_2"]
        self.store.apply_accounts([ANNA])
        self.assertEqual(list(self.colors()), ["account_1"])
        self.store.apply_accounts([ANNA, self.other(3)])
        self.assertNotIn(self.colors()["account_3"], (self.colors()["account_1"], color))
        self.store.apply_accounts([ANNA, self.other(3), {**second, "account_id": "account_9"}])
        self.assertEqual(self.colors()["account_9"], color)

    def test_four_states(self):
        state = lambda: self.store.accounts()[0]["state"]
        self.assertEqual(state(), "active")
        self.store.set_account_enabled("account_1", False, self.lock())
        self.assertEqual(state(), "off")
        self.assertTrue(self.store.apply_accounts([{**ANNA, "calendar_on": False}]))
        self.assertEqual(state(), "off_in_goa")
        self.store.apply_accounts([ANNA])
        self.assertEqual(state(), "off")
        self.assertFalse(self.store.apply_accounts([ANNA]))
        self.store.apply_accounts([])
        self.assertEqual(self.store.accounts(), [])

    def test_switching_off_drops_events_and_late_reads_and_keeps_edits(self):
        self.read(MARCH, event())
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        writes = self.store.writes(HOME)
        with SendLock(self.folder) as lock:
            self.store.set_account_enabled("account_1", False, lock)
            self.assertEqual(self.store.sendable(), [])
            self.assertIsNone(self.store.claim(operation(1), lock))
        with self.assertRaises(Outdated):
            self.store.replace_month(HOME, MARCH, [event()], writes)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM event").fetchone()[0], 0)
        self.assertEqual(self.titles(), ["Brunch"])
        self.refused("account_inactive", self.store.queue_create, operation(2), HOME, wanted())
        with SendLock(self.folder) as lock:
            self.store.set_account_enabled("account_1", True, lock)
        self.assertEqual(self.store.sendable(), [operation(1)])

    def test_late_calendar_list_of_an_inactive_account_is_dropped(self):
        self.store.apply_accounts([{**ANNA, "calendar_on": False}])
        with self.assertRaises(Outdated):
            self.store.replace_calendars("account_1", [])
        self.assertEqual(len(self.store.calendars()), 2)

    def test_edits_are_never_sent_with_another_identity(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.store.apply_accounts([{**ANNA, "identity": "tim@example.com"}])
        self.assertEqual(self.store.sendable(), [])
        self.assertIsNone(self.store.claim(operation(1), self.lock()))

    def test_switching_off_needs_the_send_lock(self):
        lock = SendLock(self.folder)
        with self.assertRaises(RuntimeError):
            self.store.set_account_enabled("account_1", False, lock)

    def test_removed_calendar_keeps_its_edits(self):
        self.read(MARCH, event(), event("e2", title="Gone"))
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.store.replace_calendars("account_1", [])
        self.assertEqual(self.titles(), ["Brunch"])
        self.assertIsNone(self.shown()[0]["calendar_id"])
        self.assertEqual(self.entry()["calendar_name"], "Home")

    def test_added_again_account_gets_its_edits_and_waits_for_send(self):
        self.read(MARCH, event(), event("e2", title="Call"), event("e3", title="Review"))
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.store.queue_create(operation(2), HOME, wanted())
        self.store.queue_delete(operation(3), self.find("e2"))
        self.send(operation(3))
        self.store.queue_update(operation(4), self.find("e3"), {"title": "Mine"})
        self.store.conflict(operation(4), event("e3", version="2", title="Theirs"))
        self.store.apply_accounts([])
        self.assertEqual([each["state"] for each in self.store.accounts()], ["removed"])
        self.assertEqual(self.titles(), ["Brunch", "Call", "Mine", "Hike"])
        self.assertEqual(self.store.sendable(), [])

        self.add_account({**ANNA, "account_id": "account_7", "identity": "tim@example.com"},
                         {**ANNA, "account_id": "account_8", "provider": "ms_graph"})
        self.assertEqual({self.entry(operation(n))["account_id"] for n in (1, 2, 3, 4)}, {"account_1"})

        self.add_account({**ANNA, "account_id": "account_9"})
        self.assertEqual({self.entry(operation(n))["account_id"] for n in (1, 2, 3, 4)}, {"account_9"})
        self.assertEqual([self.entry(operation(n))["state"] for n in (1, 2, 3, 4)], ["held", "held", "held", "conflict"])
        self.assertIsNotNone(self.entry(operation(3))["sent"])
        self.assertEqual(self.store.sendable(), [])
        home = model.key("account_9", "home")
        self.read(MARCH, event(), calendar=home)
        self.assertEqual([(each["title"], each["calendar_id"]) for each in self.shown() if each["title"] in ("Lunch", "Brunch")],
                         [("Brunch", home)])
        self.store.allow_send([operation(1)])
        self.assertEqual(self.store.sendable(), [operation(1)])


class ReadTest(StoreCase):
    ACROSS = dict(starts="2026-03-31T20:00:00Z", ends="2026-04-01T02:00:00Z")

    def months(self, key):
        return [row[0] for row in self.store.db.execute("SELECT month FROM event_month WHERE event_key = ? ORDER BY month", (key,))]

    def test_event_across_a_month_border_in_both_orders(self):
        for order in ((MARCH, APRIL), (APRIL, MARCH)):
            with self.subTest(order=order):
                for month in order:
                    self.read(month, event(**self.ACROSS))
                self.assertEqual(self.titles("2026-03-31", "2026-04-01"), ["Lunch"])
                self.assertEqual(self.titles("2026-04-01", "2026-04-02"), ["Lunch"])
                self.assertEqual(self.months(self.key()), [MARCH, APRIL])
                self.assertEqual(self.store.unread([MARCH, APRIL])[2:], [])
                for month in order:
                    self.read(month)
                self.assertEqual(self.titles(), [])

    def test_moved_event_is_shown_once_in_both_orders(self):
        moved = event(version="2")
        for order in ((MARCH, APRIL), (APRIL, MARCH)):
            with self.subTest(order=order):
                for month in (MARCH, APRIL):
                    self.read(month, event(**self.ACROSS))
                for month in order:
                    self.read(month, *([moved] if month == MARCH else []))
                    if month == APRIL:
                        # Leaving April says nothing about March, so March has to be read again.
                        self.assertIn((HOME, MARCH), self.store.unread([MARCH, APRIL]))
                        self.assertNotIn((HOME, APRIL), self.store.unread([MARCH, APRIL]))
                self.read(MARCH, moved)
                self.assertNotIn((HOME, MARCH), self.store.unread([MARCH]))
                self.restart()
                self.assertEqual([each["starts"] for each in self.shown()], ["2026-03-10T09:00:00Z"])
                self.assertEqual(self.months(self.key()), [MARCH])

    def test_reading_one_calendar_leaves_the_others(self):
        team = model.key("account_1", "team")
        self.read(MARCH, event())
        self.read(MARCH, event(title="Team lunch"), calendar=team)
        self.read(MARCH)
        self.assertEqual(self.titles(), ["Team lunch"])

    def test_failed_replacement_changes_nothing(self):
        self.read(MARCH, event())
        broken = {**event("e2"), "ends": "2026-03-01T00:00:00Z"}
        with self.assertRaises(sqlite3.IntegrityError):
            self.read(MARCH, event("e3"), broken)
        self.assertEqual([each["provider_event_id"] for each in self.shown()], ["e1"])

    def test_old_read_is_dropped_after_an_edit(self):
        self.read(MARCH, event())
        during_queue = self.store.writes(HOME)
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        during_send = self.store.writes(HOME)
        self.send()
        self.store.finish(operation(1), event(version="2", title="Brunch"))
        for writes in (during_queue, during_send):
            with self.assertRaises(Outdated):
                self.store.replace_month(HOME, MARCH, [event()], writes)
        self.assertEqual(self.titles(), ["Brunch"])
        self.assertEqual(self.store.edits(), [])

    def test_coverage(self):
        coverage = lambda first, end: self.store.range(first, end, ZONE)[1]
        self.assertEqual(coverage("2026-03-01", "2026-04-01"), {"complete": False, "read_at": None})
        for calendar, moment in ((HOME, "2026-03-09T08:00:00Z"), (model.key("account_1", "team"), "2026-03-09T07:00:00Z")):
            self.store.replace_month(calendar, MARCH, [], 0, moment)
        self.assertEqual(coverage("2026-03-01", "2026-04-01"), {"complete": True, "read_at": "2026-03-09T07:00:00Z"})
        self.assertFalse(coverage("2026-03-31", "2026-04-02")["complete"])
        self.store.set_calendar_visible(HOME, False)
        self.assertEqual(coverage("2026-03-01", "2026-04-01")["read_at"], "2026-03-09T07:00:00Z")

    def test_hidden_and_read_only_calendars(self):
        self.read(MARCH, event())
        self.store.replace_calendars("account_1", [{"provider_calendar_id": "home", "name": "Home", "writable": False, "main": True}])
        self.assertEqual(self.find()["view_only"], "read_only_calendar")
        self.refused("view_only", self.store.queue_update, operation(1), self.find(), {"title": "Brunch"})
        self.store.set_calendar_visible(HOME, False)
        self.assertEqual(self.titles(), [])


class OutboxTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.read(MARCH, event())

    def test_refreshes_keep_offline_creates_and_changes(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.store.queue_update(operation(2), self.find(), {"title": "Brunch"})
        self.read(MARCH, event(version="2", location="Bern"))
        self.assertEqual([(each["title"], each["location"]) for each in self.shown()], [("Brunch", "Bern"), ("Hike", "")])
        self.assertEqual(self.entry(operation(2))["base_version"], "1")
        self.read(MARCH)
        self.restart()
        self.assertEqual(self.titles(), ["Brunch", "Hike"])

    def test_an_edit_can_move_an_event_into_and_out_of_the_range(self):
        times = {"all_day": False, "starts": "2026-06-01T09:00:00Z", "ends": "2026-06-01T10:00:00Z", "zone": ZONE}
        self.store.queue_update(operation(1), self.find(), times)
        self.assertEqual(self.titles("2026-03-01", "2026-04-01"), [])
        self.assertEqual(self.titles("2026-06-01", "2026-06-02"), ["Lunch"])

    def test_repeated_save_is_stored_once(self):
        for _ in range(2):
            self.assertEqual(self.store.queue_create(operation(1), HOME, wanted()), operation(1))
        self.assertEqual(self.titles(), ["Lunch", "Hike"])
        self.send()
        self.store.finish(operation(1), event("new", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", title="Hike"))
        # The reply of the first Save was lost, and the event has been sent in the meantime.
        self.assertEqual(self.store.queue_create(operation(1), HOME, wanted()), self.key("new"))
        self.assertEqual(self.store.edits(), [])
        self.assertEqual(self.titles(), ["Lunch", "Hike"])
        self.assertEqual(self.store.find(operation(1))["title"], "Hike")

    def test_second_edit_joins_the_open_one_and_undoing_it_removes_the_entry(self):
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.store.queue_update(operation(2), self.find(), {"location": "Bern"})
        self.assertEqual(self.entry()["wanted"], {"title": "Brunch", "location": "Bern"})
        self.assertEqual(len(self.store.edits()), 1)
        self.store.queue_update(operation(3), self.find(), {"title": "Lunch", "location": ""})
        self.assertEqual(self.store.edits(), [])

    def test_only_one_of_two_processes_sends_an_entry(self):
        self.store.queue_delete(operation(1), self.find())
        start = lambda: subprocess.Popen([sys.executable, "-c", CLAIM, str(ROOT / "quickshell/calendar"), str(self.folder)],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        first, second = start(), start()
        for process in (first, second):
            self.addCleanup(process.communicate, timeout=20)
            self.addCleanup(process.kill)
            self.assertEqual(process.stdout.readline(), "ready\n")
        go = lambda process: (process.stdin.write("\n"), process.stdin.flush())
        go(first)
        self.assertEqual(first.stdout.readline(), "sent\n")
        go(second)
        self.assertEqual(second.stdout.readline(), "busy\n")
        go(first)
        self.assertEqual(first.stdout.readline(), "done\n")
        self.assertEqual(self.titles(), [])

    def test_claim_needs_the_send_lock(self):
        self.store.queue_delete(operation(1), self.find())
        with self.assertRaises(RuntimeError):
            self.store.claim(operation(1), SendLock(self.folder))
        self.assertEqual(self.entry()["state"], "waiting")

    def test_crash_while_sending_has_to_be_checked_first(self):
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.assertEqual(self.send()["sent"], {"title": "Brunch"})
        self.restart()
        entry = self.store.claim(operation(1), self.lock())
        self.assertEqual((entry["state"], entry["sent"]), ("sending", {"title": "Brunch"}))
        with self.assertRaises(RuntimeError):
            self.store.record_sent(operation(1))
        self.assertEqual(self.store.not_applied(operation(1), event(version="5"))["base_version"], "5")
        self.assertEqual(self.store.record_sent(operation(1))["sent"], {"title": "Brunch"})

    def test_edit_while_sending_becomes_an_update_of_the_answer(self):
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.store.queue_update(operation(2), self.find(), {"title": "Late brunch", "location": "Bern"})
        self.assertEqual(self.entry()["state"], "sending")
        self.assertEqual(self.entry()["sent"], {"title": "Brunch"})
        self.store.finish(operation(1), event(version="2", title="Brunch"))
        entry = self.entry()
        self.assertEqual((entry["state"], entry["base_version"], entry["wanted"], entry["sent"]),
                         ("waiting", "2", {"title": "Late brunch", "location": "Bern"}, None))
        self.assertEqual(self.titles(), ["Late brunch"])

    def test_new_event_edited_while_sending(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.send()
        later = {"all_day": False, "starts": "2026-03-12T09:00:00Z", "ends": "2026-03-12T12:00:00Z", "zone": ZONE}
        self.store.queue_update(operation(2), self.store.find(operation(1)), later)
        self.store.finish(operation(1), event("new", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", title="Hike"))
        entry = self.entry()
        self.assertEqual((entry["operation"], entry["provider_event_id"], entry["wanted"]), ("update", "new", later))
        self.assertEqual(self.store.find(operation(1))["key"], self.key("new"))
        self.assertEqual(self.titles(), ["Lunch", "Hike"])

    def test_deleting_a_new_event(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.store.queue_delete(operation(2), self.store.find(operation(1)))
        self.assertEqual(self.store.edits(), [])

        # Claimed but not sent yet: the sender finds nothing to send.
        self.store.queue_create(operation(3), HOME, wanted())
        self.store.claim(operation(3), self.lock())
        self.store.queue_delete(operation(4), self.store.find(operation(3)))
        self.assertIsNone(self.store.record_sent(operation(3)))

    def test_deleting_a_new_event_while_sending(self):
        def sending(number):
            self.store.queue_create(operation(number), HOME, wanted())
            self.send(operation(number))
            self.store.queue_delete(operation(number + 100), self.store.find(operation(number)))
            self.assertEqual(self.entry(operation(number))["then_delete"], 1)

        sending(1)
        self.store.finish(operation(1), event("new", version="7", title="Hike"))
        entry = self.entry()
        self.assertEqual((entry["operation"], entry["provider_event_id"], entry["base_version"], entry["state"]),
                         ("delete", "new", "7", "waiting"))
        self.send()
        self.store.finish(operation(1))
        self.assertEqual(self.titles(), ["Lunch"])

        sending(2)
        self.assertIsNone(self.store.not_applied(operation(2)))
        self.assertIsNone(self.entry(operation(2)))
        sending(3)
        self.store.fail(operation(3), "refused", "No.")
        self.assertIsNone(self.entry(operation(3)))

    def test_deleting_an_event_whose_change_is_being_sent(self):
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.store.queue_delete(operation(2), self.find())
        self.refused("pending_delete", self.store.queue_update, operation(3), self.find(), {"title": "No"})
        self.store.finish(operation(1), event(version="2", title="Brunch"))
        self.assertEqual((self.entry()["operation"], self.entry()["base_version"]), ("delete", "2"))

    def test_temporary_problem_keeps_the_sent_fields(self):
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.store.try_later(operation(1), "offline", "No connection.")
        self.assertEqual((self.entry()["state"], self.entry()["sent"]), ("waiting", {"title": "Brunch"}))
        self.assertEqual(self.store.sendable(), [operation(1)])

    def test_failed_edit_waits_for_the_user(self):
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.store.fail(operation(1), "refused", "No.")
        self.assertEqual(self.store.sendable(), [])
        self.assertIsNone(self.store.claim(operation(1), self.lock()))
        self.assertEqual((self.entry()["code"], self.entry()["sent"]), ("refused", None))
        self.store.allow_send([operation(1)])
        self.assertEqual((self.store.sendable(), self.entry()["code"]), ([operation(1)], None))

    def test_unclear_result_is_checked_again(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.send()
        self.store.fail(operation(1), "unclear", "Unknown.", unclear=True)
        self.assertEqual(self.store.sendable(), [])
        self.assertIsNotNone(self.entry()["sent"])

    def test_event_read_before_its_create_is_confirmed_is_shown_once(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.send()
        found = event("assigned", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", title="Hike")
        self.read(MARCH, event(), found, event("e2", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", title="Other"))
        self.assertEqual(sorted(self.titles()), ["Hike", "Lunch", "Other"])
        self.store.finish(operation(1), found)
        self.assertEqual(sorted(self.titles()), ["Hike", "Lunch", "Other"])

    def test_view_only_events_and_notes(self):
        self.read(MARCH, event(view_only="other_organizer"), event("e2", notes_view_only="online_meeting"))
        self.refused("view_only", self.store.queue_delete, operation(1), self.find())
        self.refused("view_only", self.store.queue_update, operation(2), self.find("e2"), {"notes": "x"})
        self.store.queue_update(operation(3), self.find("e2"), {"title": "Brunch"})
        self.assertEqual(len(self.store.edits()), 1)

    def test_discard(self):
        self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        with self.assertRaises(RuntimeError):
            self.store.discard(operation(1), SendLock(self.folder))
        self.store.discard(operation(1), self.lock())
        self.assertEqual((self.titles(), self.store.edits()), (["Lunch"], []))


class ConflictTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.read(MARCH, event())
        self.theirs = event(version="2", title="Lunch with Tim", location="Bern")

    def conflict(self, theirs, *, delete=False):
        if delete:
            self.store.queue_delete(operation(1), self.find())
        else:
            self.store.queue_update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.store.conflict(operation(1), theirs)
        self.restart()

    def test_keep_mine_applies_only_my_fields_to_the_shown_version(self):
        self.conflict(self.theirs)
        self.assertEqual(self.store.sendable(), [])
        self.refused("conflict_open", self.store.queue_update, operation(2), self.find(), {"title": "Other"})
        self.refused("changed_again", self.store.resolve, operation(1), "keep_mine", "1")
        self.store.resolve(operation(1), "keep_mine", "2")
        entry = self.entry()
        self.assertEqual((entry["state"], entry["base_version"], entry["wanted"]), ("waiting", "2", {"title": "Brunch"}))
        self.assertEqual((self.find()["title"], self.find()["location"]), ("Brunch", "Bern"))

    def test_keep_theirs(self):
        self.conflict(self.theirs)
        self.store.resolve(operation(1), "keep_theirs", "2")
        self.assertEqual((self.store.edits(), self.titles()), ([], ["Lunch with Tim"]))

    def test_same_change_on_both_sides_needs_no_send(self):
        self.conflict(event(version="2", title="Brunch"))
        self.store.resolve(operation(1), "keep_mine", "2")
        self.assertEqual(self.store.edits(), [])

    def test_delete_conflict(self):
        self.conflict(self.theirs, delete=True)
        self.refused("bad_request", self.store.resolve, operation(1), "keep_mine", "2")
        self.store.resolve(operation(1), "delete_anyway", "2")
        self.assertEqual((self.entry()["operation"], self.entry()["base_version"]), ("delete", "2"))

    def test_delete_of_a_deleted_event_is_done(self):
        self.conflict(None, delete=True)
        self.assertEqual((self.store.edits(), self.titles()), ([], []))

    def test_create_again_after_the_event_left_the_cache(self):
        self.conflict(None)
        self.read(MARCH)
        self.restart()
        self.assertEqual(self.titles(), ["Brunch"])
        for _ in range(2):
            self.store.resolve(operation(1), "create_again", None, operation(2))
        entry = self.entry(operation(2))
        self.assertEqual((entry["operation"], entry["create_id"], entry["provider_event_id"], entry["state"]),
                         ("create", operation(2), None, "waiting"))
        self.assertEqual((entry["wanted"]["title"], entry["wanted"]["starts"]), ("Brunch", "2026-03-10T09:00:00Z"))
        self.assertIsNone(self.entry())
        self.assertEqual(self.titles(), ["Brunch"])


class SeriesTest(StoreCase):
    def setUp(self):
        super().setUp()
        dates = [event(f"team-{day}", f"2026-{day}T08:00:00Z", f"2026-{day}T09:00:00Z", series_id="team", title="Team")
                 for day in ("03-02", "03-09")]
        self.read(MARCH, *dates, event())
        self.read(APRIL, event("team-04-06", "2026-04-06T07:00:00Z", "2026-04-06T08:00:00Z", series_id="team", title="Team"))
        self.series = {**event("team", "2026-01-05T08:00:00Z", "2026-01-05T09:00:00Z", title="Team", version="s1"),
                       "key": self.key("team"), "calendar_id": HOME}

    def test_one_open_entry_per_series(self):
        self.store.queue_update(operation(1), self.find("team-03-02"), {"title": "Kickoff"})
        self.refused("series_busy", self.store.queue_update, operation(2), self.series, {"title": "All"}, "series")
        self.refused("series_busy", self.store.queue_delete, operation(3), self.find("team-03-09"))
        self.store.queue_update(operation(4), self.find("team-03-02"), {"location": "Bern"})
        self.store.discard(operation(1), self.lock())
        self.store.queue_update(operation(5), self.series, {"title": "All"}, "series")
        self.refused("series_busy", self.store.queue_update, operation(6), self.find("team-03-02"), {"title": "Kickoff"})

    def test_series_edit_is_drawn_on_every_date_in_the_series_zone(self):
        times = {"all_day": False, "starts": "2026-01-05T09:30:00Z", "ends": "2026-01-05T10:00:00Z", "zone": ZONE}
        self.store.queue_update(operation(1), self.series, {"title": "Weekly", **times}, "series")
        dates = [each for each in self.shown() if each["entry"]]
        self.assertEqual([(each["title"], each["starts"], each["ends"]) for each in dates],
                         [("Weekly", "2026-03-02T09:30:00Z", "2026-03-02T10:00:00Z"),
                          ("Weekly", "2026-03-09T09:30:00Z", "2026-03-09T10:00:00Z"),
                          ("Weekly", "2026-04-06T08:30:00Z", "2026-04-06T09:00:00Z")])
        self.send()
        self.store.finish(operation(1), event("team", version="s2"))
        self.assertIn((HOME, MARCH), self.store.unread([MARCH]))
        self.assertIsNone(self.find("team"))

    def test_series_delete_removes_every_date(self):
        self.store.queue_delete(operation(1), self.series, "series")
        self.assertEqual(self.titles(), ["Team", "Team", "Lunch", "Team"])
        self.send()
        self.store.finish(operation(1))
        self.assertEqual(self.titles(), ["Lunch"])

    def test_new_series_edited_while_sending_continues_as_a_series(self):
        self.store.queue_create(operation(1), HOME, wanted(repeat={"every": "week", "until": None}))
        self.send()
        self.refused("repeat_fixed", self.store.queue_update, operation(2), self.store.find(operation(1)), {"repeat": None})
        self.store.queue_update(operation(3), self.store.find(operation(1)), {"title": "Long hike"})
        self.store.finish(operation(1), event("hikes", title="Hike"))
        self.assertEqual((self.entry()["scope"], self.entry()["wanted"]), ("series", {"title": "Long hike"}))
        self.assertIn((HOME, MARCH), self.store.unread([MARCH]))


if __name__ == "__main__":
    unittest.main()
