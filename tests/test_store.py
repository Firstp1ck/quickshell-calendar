from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "quickshell/calendar"))
from helper import event_reply
from locks import Busy, SendLock
import model
from store import ACCOUNT_COLORS, MIGRATIONS, Outdated, Refused, Store, StoreError

ZONE = "Europe/Zurich"
ANNA = {"goa_id": "account_1", "provider": "google", "identity": "anna@example.com", "label": "Anna",
        "attention": False, "calendar_on": True}


def account_id(account):
    return model.key(account["goa_id"], account["provider"], account["identity"])


ANNA_ID = account_id(ANNA)
ANNA_AGAIN = {**ANNA, "goa_id": "account_9"}
AGAIN_ID = account_id(ANNA_AGAIN)
TIM = {**ANNA, "identity": "tim@example.com", "label": "Tim"}
HOME = model.key(ANNA_ID, "home")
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
            store.recover(lock)
            for operation_id in store.sendable():
                if store.claim(operation_id, lock) and store.record_sent(operation_id, lock):
                    print("sent", flush=True)
                    sys.stdin.readline()
                    store.finish(operation_id, lock)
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
            "ends": "2026-03-12T10:00:00Z", "zone": ZONE, "repeat": None, "reminders": None, **changes}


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
            self.store.replace_calendars(account_id(account), [
                {"provider_calendar_id": "home", "name": "Home", "writable": True, "main": True},
                {"provider_calendar_id": "team", "name": "Team", "writable": True, "main": False}],
                self.store.account_revision(account_id(account)))

    def read(self, month, *events, calendar=HOME):
        self.store.replace_months(calendar, [month], events, self.store.calendar_revision(calendar))

    def shown(self, first="2026-03-01", end="2026-05-01"):
        events = self.store.range(first, end, ZONE)[0]
        return sorted(events, key=lambda each: each["starts"])

    def titles(self, *limits):
        return [each["title"] for each in self.shown(*limits)]

    def key(self, event_id="e1"):
        return model.key(ANNA_ID, "home", event_id)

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
            return self.store.record_sent(operation_id, lock)

    def update(self, operation_id, event, changed, scope="event"):
        """Save like the editor: the opened event, and the same with stored values in `changed` typed in."""
        seen = event_reply(event, ZONE)
        fields = {**seen, **{name: changed[name] for name in (*model.TEXTS, "repeat", "reminders") if name in changed},
                  **(model.local_times(changed, ZONE) if "starts" in changed else {})}
        return self.store.queue_update(operation_id, event["key"], seen, fields, ZONE, scope, event if scope == "series" else None)

    def delete(self, operation_id, event, scope="event"):
        return self.store.queue_delete(operation_id, event["key"], event_reply(event, ZONE), ZONE, scope,
                                       event if scope == "series" else None)

    def settle(self, result, operation_id, *arguments, **more):
        with SendLock(self.folder) as lock:
            return getattr(self.store, result)(operation_id, lock, *arguments, **more)

    def refused(self, code, function, *arguments):
        with self.assertRaises(Refused) as caught:
            function(*arguments)
        self.assertEqual(caught.exception.code, code)


class FileTest(StoreCase):
    def test_opening_it_again_keeps_the_locks_of_this_process(self):
        # Without its lock on these bytes, another process takes the database for unused and removes the WAL.
        code = "import fcntl, sys; fcntl.lockf(open(sys.argv[1], 'r+b'), fcntl.LOCK_EX | fcntl.LOCK_NB, 510, 0x40000002)"
        with Store(self.folder):
            pass
        result = subprocess.run([sys.executable, "-c", code, str(self.folder / "calendar.sqlite3")],
                                capture_output=True, text=True, timeout=20)
        self.assertIn("BlockingIOError", result.stderr)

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

    def test_an_older_database_keeps_everything(self):
        folder = self.folder.parent / "older"
        with patch("store.MIGRATIONS", MIGRATIONS[:2]), Store(folder) as store:
            store.apply_accounts([ANNA, TIM])
            store.replace_calendars(ANNA_ID, [{"provider_calendar_id": "home", "name": "Home", "writable": True, "main": True}],
                                    store.account_revision(ANNA_ID))
            store.replace_months(HOME, [MARCH], [event()], store.calendar_revision(HOME))
            tables = [row[0] for row in store.db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")]
            rows = lambda each: {name: [tuple(row) for row in each.db.execute(f"SELECT * FROM {name}")] for name in tables}
            before = rows(store)
            with self.assertRaises(sqlite3.IntegrityError):
                store.db.execute("UPDATE account SET provider = 'webdav'")
        with Store(folder) as store:
            self.assertEqual(rows(store), before)
            self.assertEqual(store.db.execute("PRAGMA foreign_key_check").fetchall(), [])
            store.apply_accounts([{**ANNA, "goa_id": "account_5", "provider": "webdav"}])
            # Rows still go away with their account.
            store.db.execute("DELETE FROM account")
            self.assertEqual(store.db.execute("SELECT count(*) FROM event").fetchone()[0], 0)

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
        return {**ANNA, "goa_id": f"account_{number}", "identity": f"{number}@example.com", **changes}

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
        self.assertEqual([colors[account_id(each)] for each in accounts], [*ACCOUNT_COLORS, *ACCOUNT_COLORS[:2]])
        self.restart()
        self.store.apply_accounts(accounts)
        self.assertEqual(self.colors(), colors)

    def test_added_again_account_keeps_its_color(self):
        second = self.other(2)
        self.store.apply_accounts([ANNA, second])
        color = self.colors()[account_id(second)]
        self.store.apply_accounts([ANNA])
        self.assertEqual(list(self.colors()), [ANNA_ID])
        self.store.apply_accounts([ANNA, self.other(3)])
        self.assertNotIn(self.colors()[account_id(self.other(3))], (self.colors()[ANNA_ID], color))
        again = {**second, "goa_id": "account_9"}
        self.store.apply_accounts([ANNA, self.other(3), again])
        self.assertEqual(self.colors()[account_id(again)], color)

    def test_four_states(self):
        state = lambda: self.store.accounts()[0]["state"]
        self.assertEqual(state(), "active")
        self.store.set_account_enabled(ANNA_ID, False, self.lock())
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
        self.update(operation(1), self.find(), {"title": "Brunch"})
        writes = self.store.calendar_revision(HOME)
        with SendLock(self.folder) as lock:
            self.store.set_account_enabled(ANNA_ID, False, lock)
            self.assertEqual(self.store.sendable(), [])
            self.assertIsNone(self.store.claim(operation(1), lock))
        with self.assertRaises(Outdated):
            self.store.replace_months(HOME, [MARCH], [event()], writes)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM event").fetchone()[0], 0)
        self.assertEqual(self.titles(), ["Brunch"])
        self.refused("account_inactive", self.store.queue_create, operation(2), HOME, wanted())
        with SendLock(self.folder) as lock:
            self.store.set_account_enabled(ANNA_ID, True, lock)
        self.assertEqual(self.store.sendable(), [operation(1)])

    def test_late_calendar_list_of_an_inactive_account_is_dropped(self):
        revision = self.store.account_revision(ANNA_ID)
        self.store.apply_accounts([{**ANNA, "calendar_on": False}])
        with self.assertRaises(Outdated):
            self.store.replace_calendars(ANNA_ID, [], revision)
        with self.assertRaises(Outdated):
            self.store.account_revision(ANNA_ID)
        self.assertEqual(len(self.store.calendars()), 2)

    def test_edits_are_never_sent_with_another_identity(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.store.apply_accounts([{**ANNA, "identity": "tim@example.com"}])
        self.assertEqual(self.store.sendable(), [])
        self.assertIsNone(self.store.claim(operation(1), self.lock()))

    def test_another_identity_under_a_known_goa_id_is_another_account(self):
        self.read(MARCH, event(), event("e2", title="Private"))
        self.update(operation(1), self.find(), {"title": "Brunch"})
        entry = self.entry()
        self.assertTrue(self.store.apply_accounts([TIM]))
        self.assertEqual((self.titles(), self.store.calendars()), (["Brunch"], []))
        self.assertEqual([(each["id"], each["goa_id"], each["state"]) for each in self.store.accounts()],
                         [(account_id(TIM), "account_1", "active"), (ANNA_ID, "account_1", "removed")])
        self.assertEqual((self.entry(), self.store.sendable()), (entry, []))

        # Anna comes back, under the same GOA ID or another one, and has to send her edit herself.
        for anna in (ANNA, ANNA_AGAIN):
            self.store.apply_accounts([anna])
            self.assertEqual((self.entry()["account_id"], self.entry()["needs_send"]), (account_id(anna), 1))
            self.assertEqual(self.store.sendable(), [])

    def test_reads_of_a_provider_never_reach_another_one_under_the_same_goa_id(self):
        microsoft = {**ANNA, "provider": "ms_graph"}
        self.store.apply_accounts([microsoft])
        revision = self.store.account_revision(account_id(microsoft))
        self.store.apply_accounts([ANNA])
        with self.assertRaises(Outdated):
            self.store.replace_calendars(account_id(microsoft), [], revision)
        self.assertNotEqual(self.store.account_revision(ANNA_ID), revision)
        self.store.apply_accounts([microsoft])
        with self.assertRaises(Outdated):
            self.store.replace_calendars(account_id(microsoft), [], revision)

    def test_an_open_editor_never_reaches_the_event_of_another_identity(self):
        self.read(MARCH, event())
        opened = self.find()
        self.add_account(TIM)
        self.read(MARCH, event(title="Tim's"), calendar=model.key(account_id(TIM), "home"))
        self.refused("account_inactive", self.delete, operation(1), opened)
        self.refused("account_inactive", self.update, operation(2), opened, {"title": "Brunch"})
        self.assertEqual((self.store.edits(), self.titles()), ([], ["Tim's"]))

    def test_a_claimed_edit_stays_with_its_account_when_the_identity_changes(self):
        self.read(MARCH, event(), event("e2", title="Call"))
        for number, event_id in ((1, "e1"), (2, "e2")):
            self.update(operation(number), self.find(event_id), {"title": "Brunch"})
        with SendLock(self.folder) as lock:
            self.store.claim(operation(1), lock)
            self.store.record_sent(operation(1), lock)
            self.store.claim(operation(2), lock)
            before = [self.entry(operation(number)) for number in (1, 2)]
            self.store.apply_accounts([TIM])
            self.assertEqual([self.entry(operation(number)) for number in (1, 2)], before)
            self.store.finish(operation(1), lock, event(version="2", title="Brunch"))
            # The second request has not left yet, and its account is gone.
            self.assertIsNone(self.store.record_sent(operation(2), lock))
        self.assertIsNone(self.entry(operation(1)))
        self.assertIsNone(self.entry(operation(2))["sent"])

    def test_needs_send_survives_everything_but_send(self):
        self.read(MARCH, event())
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.settle("conflict", operation(1), event(version="2", title="Theirs"))
        self.store.queue_create(operation(2), HOME, wanted())
        self.send(operation(2))
        self.settle("fail", operation(2), "refused", "No.")
        self.store.apply_accounts([])
        self.add_account(ANNA_AGAIN)
        self.store.resolve(operation(1), "keep_mine", "2")
        self.update(operation(3), self.store.find(operation(2)), {"title": "Walk"})
        self.assertEqual([self.entry(operation(n))["state"] for n in (1, 2)], ["waiting", "waiting"])
        self.restart()
        self.assertEqual(self.store.sendable(), [])
        self.assertIsNone(self.store.claim(operation(2), self.lock()))
        self.store.allow_send([operation(2)])
        self.assertEqual(self.store.sendable(), [operation(2)])

    def test_an_edit_being_sent_moves_to_the_added_account_after_recovery(self):
        self.read(MARCH, event())
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.store.apply_accounts([ANNA_AGAIN])
        self.assertEqual((self.entry()["account_id"], self.entry()["state"]), (ANNA_ID, "sending"))
        with SendLock(self.folder) as lock:
            self.store.recover(lock)
        self.store.apply_accounts([ANNA_AGAIN])
        entry = self.entry()
        self.assertEqual((entry["account_id"], entry["needs_send"], entry["sent"]), (AGAIN_ID, 1, {"title": "Brunch"}))

    def test_two_reads_of_the_accounts_do_not_overlap(self):
        def fetch():
            with patch("store.ACCOUNTS_LOCK_SECONDS", 0.1), Store(self.folder) as other, self.assertRaises(Busy):
                other.refresh_accounts(lambda: self.fail("The second read has to wait"))
            return [{**ANNA, "label": "New"}]
        self.assertTrue(self.store.refresh_accounts(fetch))
        self.assertEqual(self.store.accounts()[0]["label"], "New")

    def test_switching_off_needs_the_send_lock(self):
        lock = SendLock(self.folder)
        with self.assertRaises(RuntimeError):
            self.store.set_account_enabled(ANNA_ID, False, lock)

    def test_removed_calendar_keeps_its_edits(self):
        self.read(MARCH, event(), event("e2", title="Gone"))
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.store.replace_calendars(ANNA_ID, [], self.store.account_revision(ANNA_ID))
        self.assertEqual(self.titles(), ["Brunch"])
        self.assertIsNone(self.shown()[0]["calendar_id"])
        self.assertEqual(self.entry()["calendar_name"], "Home")

    def test_added_again_account_gets_its_edits_and_waits_for_send(self):
        self.read(MARCH, event(), event("e2", title="Call"), event("e3", title="Review"))
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.store.queue_create(operation(2), HOME, wanted())
        self.delete(operation(3), self.find("e2"))
        self.send(operation(3))
        self.settle("try_later", operation(3), "offline", "No connection.")
        self.update(operation(4), self.find("e3"), {"title": "Mine"})
        self.send(operation(4))
        self.settle("conflict", operation(4), event("e3", version="2", title="Theirs"))
        self.store.apply_accounts([])
        self.assertEqual([each["state"] for each in self.store.accounts()], ["removed"])
        self.assertEqual(self.titles(), ["Brunch", "Call", "Mine", "Hike"])
        self.assertEqual(self.store.sendable(), [])

        self.add_account({**ANNA, "goa_id": "account_7", "identity": "tim@example.com"},
                         {**ANNA, "goa_id": "account_8", "provider": "ms_graph"})
        self.assertEqual({self.entry(operation(n))["account_id"] for n in (1, 2, 3, 4)}, {ANNA_ID})

        self.add_account(ANNA_AGAIN)
        self.assertEqual({self.entry(operation(n))["account_id"] for n in (1, 2, 3, 4)}, {AGAIN_ID})
        self.assertEqual([self.entry(operation(n))["state"] for n in (1, 2, 3, 4)], ["waiting", "waiting", "waiting", "conflict"])
        self.assertEqual([self.entry(operation(n))["needs_send"] for n in (1, 2, 3, 4)], [1, 1, 1, 1])
        self.assertIsNotNone(self.entry(operation(3))["sent"])
        self.assertEqual(self.store.sendable(), [])
        home = model.key(AGAIN_ID, "home")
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
                        # March has to be read again, unless it already showed the event at its new time.
                        self.assertEqual((HOME, MARCH) in self.store.unread([MARCH, APRIL]), order[0] == APRIL)
                        self.assertNotIn((HOME, APRIL), self.store.unread([MARCH, APRIL]))
                self.read(MARCH, moved)
                self.assertNotIn((HOME, MARCH), self.store.unread([MARCH]))
                self.restart()
                self.assertEqual([each["starts"] for each in self.shown()], ["2026-03-10T09:00:00Z"])
                self.assertEqual(self.months(self.key()), [MARCH])

    def test_an_event_found_at_its_new_time_survives_a_read_of_its_old_month(self):
        self.read(MARCH, event(**self.ACROSS))
        self.read(APRIL, event(**self.ACROSS))
        self.read(APRIL, event(version="2", starts="2026-04-10T09:00:00Z", ends="2026-04-10T10:00:00Z"))
        self.read(MARCH)
        self.assertEqual(self.titles("2026-04-01", "2026-05-01"), ["Lunch"])
        self.assertEqual(self.months(self.key()), [APRIL])
        self.assertNotIn((HOME, APRIL), self.store.unread([APRIL]))
        self.read(APRIL)
        self.assertEqual(self.titles(), [])

    def test_an_event_without_length_on_the_edge_of_a_read_stays(self):
        edge = event(starts="2026-03-31T00:00:00Z", ends="2026-03-31T00:00:00Z")
        self.store.replace_months(HOME, [MARCH, APRIL], [edge], self.store.calendar_revision(HOME))
        # The provider leaves out what ends exactly where the range of April begins.
        self.read(APRIL)
        self.assertEqual((self.titles(), self.months(self.key())), (["Lunch"], [MARCH]))

    def test_reading_one_calendar_leaves_the_others(self):
        team = model.key(ANNA_ID, "team")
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
        during_queue = self.store.calendar_revision(HOME)
        self.update(operation(1), self.find(), {"title": "Brunch"})
        during_send = self.store.calendar_revision(HOME)
        self.send()
        self.settle("finish", operation(1), event(version="2", title="Brunch"))
        for writes in (during_queue, during_send):
            with self.assertRaises(Outdated):
                self.store.replace_months(HOME, [MARCH], [event()], writes)
        self.assertEqual(self.titles(), ["Brunch"])
        self.assertEqual(self.store.edits(), [])

    def test_old_read_is_dropped_after_switching_off_and_on(self):
        revision, listing = self.store.calendar_revision(HOME), self.store.account_revision(ANNA_ID)
        with SendLock(self.folder) as lock:
            self.store.set_account_enabled(ANNA_ID, False, lock)
            self.store.set_account_enabled(ANNA_ID, True, lock)
        with self.assertRaises(Outdated):
            self.store.replace_months(HOME, [MARCH], [event()], revision)
        with self.assertRaises(Outdated):
            self.store.replace_calendars(ANNA_ID, [], listing)

    def test_old_read_is_dropped_after_the_calendar_or_account_came_back(self):
        revision = self.store.calendar_revision(HOME)
        self.store.replace_calendars(ANNA_ID, [], self.store.account_revision(ANNA_ID))
        self.add_account(ANNA)
        with self.assertRaises(Outdated):
            self.store.replace_months(HOME, [MARCH], [event()], revision)
        revision = self.store.calendar_revision(HOME)
        self.store.apply_accounts([])
        self.add_account(ANNA)
        with self.assertRaises(Outdated):
            self.store.replace_months(HOME, [MARCH], [event()], revision)

    def test_the_slower_of_two_overlapping_reads_is_dropped(self):
        revision, listing = self.store.calendar_revision(HOME), self.store.account_revision(ANNA_ID)
        self.store.replace_months(HOME, [MARCH], [event(version="2", title="New")], revision)
        with self.assertRaises(Outdated):
            self.store.replace_months(HOME, [MARCH], [event(title="Old")], revision)
        self.assertEqual(self.titles(), ["New"])
        self.add_account(ANNA)
        with self.assertRaises(Outdated):
            self.store.replace_calendars(ANNA_ID, [], listing)
        self.assertEqual(len(self.store.calendars()), 2)

    def test_one_read_of_several_months(self):
        self.store.replace_months(HOME, [MARCH, APRIL], [event(**self.ACROSS), event("e2")], self.store.calendar_revision(HOME))
        self.assertEqual((self.months(self.key()), self.months(self.key("e2"))), ([MARCH, APRIL], [MARCH]))
        self.assertNotIn(HOME, [calendar for calendar, _ in self.store.unread([MARCH, APRIL])])

    def test_stale_months_are_shown_but_not_complete(self):
        self.store.set_calendar_visible(model.key(ANNA_ID, "team"), False)
        for month in (MARCH, APRIL):
            self.read(month, event(**self.ACROSS), *([event("e2")] if month == MARCH else []))
        complete = lambda first, end: self.store.range(first, end, ZONE)[1]["complete"]
        self.assertTrue(complete("2026-03-01", "2026-05-01"))
        self.read(APRIL, event(version="2", starts="2026-03-31T21:00:00Z", ends="2026-04-01T02:00:00Z"))
        self.assertFalse(complete("2026-03-01", "2026-04-01"))
        self.assertTrue(complete("2026-04-01", "2026-05-01"))
        self.assertEqual(self.titles("2026-03-01", "2026-03-20"), ["Lunch"])
        self.assertIn((HOME, MARCH), self.store.unread([MARCH]))

    def test_old_months_are_read_again(self):
        self.store.replace_months(HOME, [MARCH], [], self.store.calendar_revision(HOME), "2026-03-09T08:00:00Z")
        self.assertNotIn((HOME, MARCH), self.store.unread([MARCH], "2026-03-09T08:00:00Z"))
        self.assertIn((HOME, MARCH), self.store.unread([MARCH], "2026-03-09T08:00:01Z"))

    def test_marks_tell_what_another_connection_changed(self):
        self.read(MARCH, event())
        with Store(self.folder) as other:
            version, marks = other.data_version(), other.marks()

            def differs():
                nonlocal marks
                before, marks = marks, other.marks()
                return {what for what in marks if marks[what] != before[what]}
            self.assertEqual(other.data_version(), version)
            self.store.apply_accounts([ANNA])
            self.assertNotEqual(other.data_version(), version)
            self.assertEqual(differs(), set())
            self.read(MARCH, event())
            self.assertEqual(differs(), {"events"})
            self.store.set_calendar_visible(HOME, False)
            self.assertEqual(differs(), {"events", "calendars"})
            self.update(operation(1), self.find(), {"title": "Brunch"})
            self.assertEqual(differs(), {"events", "accounts"})
            self.store.record_sync(ANNA_ID, "sign_in_needed")
            self.assertEqual(differs(), {"accounts"})
        self.assertTrue(self.store.accounts()[0]["attention"])

    def test_reminders(self):
        self.read(MARCH, event(reminders=[30, 10, 30]))
        self.assertEqual(self.find()["reminders"], [10, 30])
        # The answer to an edit may not say them.
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.settle("finish", operation(1), event(version="2", title="Brunch", reminders=None))
        self.assertEqual((self.find()["title"], self.find()["reminders"]), ("Brunch", [10, 30]))
        self.read(MARCH, event(version="2", reminders=[]))
        self.assertEqual(self.find()["reminders"], [])
        for wrong in ("", "3", "{}", '["5"]', "[1.5]", "[null]", "[[5]]"):
            with self.subTest(wrong=wrong), self.assertRaises(sqlite3.IntegrityError):
                self.store.db.execute("UPDATE event SET reminders = ?", (wrong,))

    def test_a_wanted_reminder_is_shown_before_it_was_sent(self):
        self.read(MARCH, event(reminders=[10]))
        for reminders in ([30], [], None):
            with self.subTest(reminders=reminders):
                self.update(operation(1), self.find(), {"reminders": reminders})
                self.assertEqual((self.find()["reminders"], self.entry()["wanted"]), (reminders, {"reminders": reminders}))
                self.store.db.execute("DELETE FROM operation")
        self.update(operation(1), self.find(), {"reminders": [10]})
        self.assertIsNone(self.entry())
        self.store.queue_create(operation(2), HOME, wanted(reminders=[5]))
        self.assertEqual(self.store.find(operation(2))["reminders"], [5])
        self.store.queue_create(operation(3), HOME, wanted())
        self.assertIsNone(self.store.find(operation(3))["reminders"])

    def test_a_reminder_the_provider_cannot_store_is_refused(self):
        office = {**ANNA, "goa_id": "account_2", "provider": "ms_graph"}
        self.add_account(ANNA, office)
        calendar = model.key(account_id(office), "home")
        self.read(MARCH, event(reminders=[10]), calendar=calendar)
        find = lambda: self.store.find(model.key(account_id(office), "home", "e1"))
        for reminders in ([5, 10], None):
            with self.subTest(reminders=reminders), self.assertRaises(model.Invalid) as caught:
                self.update(operation(1), find(), {"reminders": reminders})
            self.assertEqual(caught.exception.field, "reminders")
        with self.assertRaises(model.Invalid):
            self.store.queue_create(operation(2), calendar, wanted(reminders=[5, 10]))
        self.store.queue_create(operation(2), calendar, wanted())
        self.update(operation(3), self.store.find(operation(2)), {"reminders": [5]})
        self.update(operation(4), self.store.find(operation(2)), {"reminders": None})
        # Once the create may have arrived, only a change can follow.
        self.send(operation(2))
        with self.assertRaises(model.Invalid):
            self.update(operation(5), {**self.store.find(operation(2)), "reminders": [5]}, {"reminders": None})
        self.update(operation(1), find(), {"reminders": [5]})
        self.assertEqual(self.entry()["wanted"], {"reminders": [5]})

    def test_coverage(self):
        team = model.key(ANNA_ID, "team")
        coverage = lambda first, end, before="": self.store.range(first, end, ZONE, before)[1]
        self.assertEqual(coverage("2026-03-01", "2026-04-01"),
                         {"complete": False, "read_at": None, "unread": sorted([(HOME, MARCH), (team, MARCH)])})
        for calendar, moment in ((HOME, "2026-03-09T08:00:00Z"), (team, "2026-03-09T07:00:00Z")):
            self.store.replace_months(calendar, [MARCH], [], self.store.calendar_revision(calendar), moment)
        self.assertEqual(coverage("2026-03-01", "2026-04-01"), {"complete": True, "read_at": "2026-03-09T07:00:00Z", "unread": []})
        self.assertEqual(coverage("2026-03-01", "2026-04-01", "2026-03-09T07:30:00Z"),
                         {"complete": False, "read_at": "2026-03-09T07:00:00Z", "unread": [(team, MARCH)]})
        self.assertFalse(coverage("2026-03-31", "2026-04-02")["complete"])
        self.store.set_calendar_visible(HOME, False)
        self.assertEqual(coverage("2026-03-01", "2026-04-01")["read_at"], "2026-03-09T07:00:00Z")

    def test_hidden_and_read_only_calendars(self):
        self.read(MARCH, event())
        self.store.replace_calendars(ANNA_ID, [{"provider_calendar_id": "home", "name": "Home", "writable": False, "main": True}],
                                     self.store.account_revision(ANNA_ID))
        self.assertEqual(self.find()["view_only"], "read_only_calendar")
        self.refused("view_only", self.update, operation(1), self.find(), {"title": "Brunch"})
        self.store.set_calendar_visible(HOME, False)
        self.assertEqual(self.titles(), [])


class OutboxTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.read(MARCH, event())

    def test_refreshes_keep_offline_creates_and_changes(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.update(operation(2), self.find(), {"title": "Brunch"})
        self.read(MARCH, event(version="2", location="Bern"))
        self.assertEqual([(each["title"], each["location"]) for each in self.shown()], [("Brunch", "Bern"), ("Hike", "")])
        self.assertEqual(self.entry(operation(2))["base_version"], "1")
        self.read(MARCH)
        self.restart()
        self.assertEqual(self.titles(), ["Brunch", "Hike"])

    def test_an_edit_can_move_an_event_into_and_out_of_the_range(self):
        times = {"all_day": False, "starts": "2026-06-01T09:00:00Z", "ends": "2026-06-01T10:00:00Z", "zone": ZONE}
        self.update(operation(1), self.find(), times)
        self.assertEqual(self.titles("2026-03-01", "2026-04-01"), [])
        self.assertEqual(self.titles("2026-06-01", "2026-06-02"), ["Lunch"])

    def test_repeated_save_is_stored_once(self):
        for _ in range(2):
            self.assertEqual(self.store.queue_create(operation(1), HOME, wanted()), operation(1))
        self.assertEqual(self.titles(), ["Lunch", "Hike"])
        self.send()
        self.settle("finish", operation(1), event("new", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", title="Hike"))
        # The reply of the first Save was lost, and the event has been sent in the meantime.
        self.assertEqual(self.store.queue_create(operation(1), HOME, wanted()), self.key("new"))
        self.assertEqual(self.store.edits(), [])
        self.assertEqual(self.titles(), ["Lunch", "Hike"])
        self.assertEqual(self.store.find(operation(1))["title"], "Hike")

    def test_a_save_repeated_much_later_changes_nothing(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        opened = self.find()
        self.send()
        self.settle("finish", operation(1), event(version="2", title="Brunch"))
        with patch.object(model, "now", return_value="2036-01-01T00:00:00Z"):
            self.store.queue_create(operation(2), HOME, wanted())
            self.assertEqual(self.update(operation(1), opened, {"title": "Again"}), self.key())
        self.assertEqual([each["title"] for each in self.store.edits()], ["Hike"])

    def test_a_new_series_cannot_move_past_its_last_day(self):
        def move(day):
            times = {"all_day": False, "starts": f"2026-03-{day}T09:00:00Z", "ends": f"2026-03-{day}T10:00:00Z"}
            self.update(operation(day), self.store.find(operation(1)), times)
        self.store.queue_create(operation(1), HOME, wanted(repeat={"every": "week", "until": "2026-03-12"}))
        with self.assertRaises(model.Invalid) as caught:
            move(13)
        self.assertEqual(caught.exception.field, "repeat")
        self.assertEqual(self.entry()["wanted"]["starts"], "2026-03-12T09:00:00Z")
        move(11)
        self.assertEqual(self.entry()["wanted"]["starts"], "2026-03-11T09:00:00Z")

    def confirmed(self, **more):
        """Create an event, keep the draft that an editor opened, and let the provider confirm it."""
        self.store.queue_create(operation(1), HOME, wanted(**more))
        draft = self.store.find(operation(1))
        self.send()
        self.settle("finish", operation(1), event("new", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", title="Hike"))
        return draft

    def test_editor_opened_before_the_create_was_confirmed(self):
        draft = self.confirmed()
        self.read(MARCH, event("new", "2026-03-12T11:00:00Z", "2026-03-12T12:00:00Z", version="2", title="Theirs"))
        self.assertEqual(self.update(operation(2), draft, {"location": "Bern"}), self.key("new"))
        entry = self.entry(operation(2))
        # The provider is at version 2, which the user never saw, so the edit has to run into a conflict.
        self.assertEqual((entry["base_version"], entry["wanted"]), ("1", {"location": "Bern"}))
        self.assertEqual((entry["base"]["title"], entry["base"]["starts"]), ("Hike", "2026-03-12T09:00:00Z"))
        self.store.discard(operation(2), self.lock())
        self.delete(operation(3), draft)
        entry = self.entry(operation(3))
        self.assertEqual((entry["operation"], entry["provider_event_id"], entry["base_version"]), ("delete", "new", "1"))

    def test_a_sent_event_is_found_by_its_first_key(self):
        self.confirmed()
        self.assertEqual(self.store.current(operation(1))["key"], self.key("new"))
        self.assertIsNone(self.store.current(operation(9)))

    def test_a_sent_series_is_found_as_its_first_date(self):
        self.store.queue_create(operation(1), HOME, wanted(repeat={"every": "week", "until": None}))
        self.assertEqual(self.store.current(operation(1))["key"], operation(1))
        self.send()
        self.settle("finish", operation(1), event("new", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", title="Hike"))
        self.assertIsNone(self.store.current(operation(1)))
        self.read(MARCH, event("other", "2026-03-02T09:00:00Z", "2026-03-02T10:00:00Z", series_id="else"),
                  *(event(f"new-{day}", f"2026-03-{day}T09:00:00Z", f"2026-03-{day}T10:00:00Z", series_id="new") for day in (19, 12)))
        for key in (operation(1), self.key("new")):
            self.assertEqual(self.store.current(key)["key"], self.key("new-12"))

    def test_editor_opened_before_a_repeating_create_was_confirmed(self):
        draft = self.confirmed(repeat={"every": "week", "until": None})
        self.refused("changed_again", self.update, operation(2), draft, {"title": "All"})
        self.refused("changed_again", self.delete, operation(3), draft)
        self.assertEqual(self.store.edits(), [])

    def test_editor_opened_before_a_newer_version_was_read(self):
        opened = self.find()
        self.read(MARCH, event(version="2", title="Theirs", location="Bern", starts="2026-03-10T09:30:00Z"))
        self.update(operation(1), opened, {"notes": "Bring cake"})
        entry = self.entry()
        self.assertEqual((entry["base_version"], entry["wanted"]), ("1", {"notes": "Bring cake"}))
        self.assertEqual((entry["base"]["title"], entry["base"]["location"], entry["base"]["starts"]),
                         ("Lunch", "", "2026-03-10T09:00:00Z"))

    def test_second_edit_joins_the_open_one_and_undoing_it_removes_the_entry(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.update(operation(2), self.find(), {"location": "Bern"})
        self.assertEqual(self.entry()["wanted"], {"title": "Brunch", "location": "Bern"})
        self.assertEqual(len(self.store.edits()), 1)
        self.update(operation(3), self.find(), {"title": "Lunch", "location": ""})
        self.assertEqual(self.store.edits(), [])

    def test_only_one_of_two_processes_sends_an_entry(self):
        self.delete(operation(1), self.find())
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
        self.delete(operation(1), self.find())
        with self.assertRaises(RuntimeError):
            self.store.claim(operation(1), SendLock(self.folder))
        self.assertEqual(self.entry()["state"], "waiting")

    def test_crash_while_sending_has_to_be_checked_first(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.assertEqual(self.send()["sent"], {"title": "Brunch"})
        self.restart()
        lock = self.lock()
        self.assertIsNone(self.store.claim(operation(1), lock))
        self.store.recover(lock)
        entry = self.store.claim(operation(1), lock)
        self.assertEqual((entry["state"], entry["sent"]), ("sending", {"title": "Brunch"}))
        with self.assertRaises(RuntimeError):
            self.store.record_sent(operation(1), lock)
        self.assertEqual(self.store.not_applied(operation(1), lock, event(version="5"))["base_version"], "5")
        self.assertEqual(self.store.record_sent(operation(1), lock)["sent"], {"title": "Brunch"})

    def test_nothing_is_recorded_for_an_entry_that_became_a_delete(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        lock = self.lock()
        checked = self.store.claim(operation(1), lock)
        self.delete(operation(2), self.find())
        now = self.store.record_sent(operation(1), lock, checked)
        self.assertEqual((now["operation"], now["sent"], now["sent_at"]), ("delete", None, None))
        self.assertEqual(self.store.record_sent(operation(1), lock, now)["sent"], {})

    def test_a_save_does_not_allow_an_unclear_create_to_be_repeated(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.send()
        self.settle("fail", operation(1), "unclear", "Unknown.", unclear=True)
        self.update(operation(2), self.store.find(operation(1)), {"title": "Walk"})
        self.assertEqual((self.entry()["state"], self.entry()["send_again"]), ("waiting", 0))
        self.settle_unclear_again()
        self.store.allow_send([operation(1)])
        self.assertEqual((self.entry()["state"], self.entry()["send_again"]), ("waiting", 1))

    def settle_unclear_again(self):
        with SendLock(self.folder) as lock:
            self.store.claim(operation(1), lock)
            self.store.fail(operation(1), lock, "unclear", "Unknown.", unclear=True)

    def test_only_the_holder_of_the_send_lock_settles_a_claim(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        with SendLock(self.folder) as old:
            self.store.claim(operation(1), old)
            self.store.record_sent(operation(1), old)
        other_folder = SendLock(self.folder.parent / "other")
        other_folder.path.parent.mkdir()
        with SendLock(self.folder) as new, other_folder:
            self.store.recover(new)
            self.store.claim(operation(1), new)
            before = self.entry()
            for lock in (old, other_folder, None):
                for call in (lambda: self.store.record_sent(operation(1), lock),
                             lambda: self.store.not_applied(operation(1), lock),
                             lambda: self.store.try_later(operation(1), lock, "offline", ""),
                             lambda: self.store.fail(operation(1), lock, "refused", ""),
                             lambda: self.store.conflict(operation(1), lock, event(version="2")),
                             lambda: self.store.finish(operation(1), lock, event(version="2")),
                             lambda: self.store.recover(lock)):
                    with self.assertRaises(RuntimeError):
                        call()
            self.assertEqual(self.entry(), before)
            self.store.finish(operation(1), new, event(version="2", title="Brunch"))
        self.assertEqual(self.store.edits(), [])

    def test_only_a_claimed_entry_can_be_settled(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        with self.assertRaises(RuntimeError):
            self.settle("finish", operation(1), event(version="2"))
        self.assertEqual(self.entry()["state"], "waiting")

    def test_edit_while_sending_becomes_an_update_of_the_answer(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.update(operation(2), self.find(), {"title": "Late brunch", "location": "Bern"})
        self.assertEqual(self.entry()["state"], "sending")
        self.assertEqual(self.entry()["sent"], {"title": "Brunch"})
        self.settle("finish", operation(1), event(version="2", title="Brunch"))
        entry = self.entry()
        self.assertEqual((entry["state"], entry["base_version"], entry["wanted"], entry["sent"]),
                         ("waiting", "2", {"title": "Late brunch", "location": "Bern"}, None))
        self.assertEqual(self.titles(), ["Late brunch"])

    def test_new_event_edited_while_sending(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.send()
        later = {"all_day": False, "starts": "2026-03-12T09:00:00Z", "ends": "2026-03-12T12:00:00Z", "zone": ZONE}
        self.update(operation(2), self.store.find(operation(1)), later)
        self.settle("finish", operation(1), event("new", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", title="Hike"))
        entry = self.entry()
        self.assertEqual((entry["operation"], entry["provider_event_id"], entry["wanted"]), ("update", "new", later))
        self.assertEqual(self.store.find(operation(1))["key"], self.key("new"))
        self.assertEqual(self.titles(), ["Lunch", "Hike"])

    def test_deleting_a_new_event(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.delete(operation(2), self.store.find(operation(1)))
        self.assertEqual(self.store.edits(), [])

        # Claimed but not sent yet: the sender finds nothing to send.
        self.store.queue_create(operation(3), HOME, wanted())
        lock = self.lock()
        self.store.claim(operation(3), lock)
        self.delete(operation(4), self.store.find(operation(3)))
        self.assertIsNone(self.store.record_sent(operation(3), lock))

    def test_deleting_a_new_event_while_sending(self):
        def sending(number):
            self.store.queue_create(operation(number), HOME, wanted())
            self.send(operation(number))
            self.delete(operation(number + 100), self.store.find(operation(number)))
            self.assertEqual(self.entry(operation(number))["then_delete"], 1)

        sending(1)
        self.settle("finish", operation(1), event("new", version="7", title="Hike"))
        entry = self.entry()
        self.assertEqual((entry["operation"], entry["provider_event_id"], entry["base_version"], entry["state"]),
                         ("delete", "new", "7", "waiting"))
        self.send()
        self.settle("finish", operation(1))
        self.assertEqual(self.titles(), ["Lunch"])

        sending(2)
        self.assertIsNone(self.settle("not_applied", operation(2)))
        self.assertIsNone(self.entry(operation(2)))
        sending(3)
        self.settle("fail", operation(3), "refused", "No.")
        self.assertIsNone(self.entry(operation(3)))

    def test_deleting_an_event_whose_change_is_being_sent(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.delete(operation(2), self.find())
        self.refused("pending_delete", self.update, operation(3), self.find(), {"title": "No"})
        self.settle("finish", operation(1), event(version="2", title="Brunch"))
        self.assertEqual((self.entry()["operation"], self.entry()["base_version"]), ("delete", "2"))

    def test_temporary_problem_keeps_the_sent_fields(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.settle("try_later", operation(1), "offline", "No connection.")
        self.assertEqual((self.entry()["state"], self.entry()["sent"]), ("waiting", {"title": "Brunch"}))
        self.assertEqual(self.store.sendable(), [operation(1)])

    def test_failed_edit_waits_for_the_user(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.settle("fail", operation(1), "refused", "No.")
        self.assertEqual(self.store.sendable(), [])
        self.assertIsNone(self.store.claim(operation(1), self.lock()))
        self.assertEqual((self.entry()["code"], self.entry()["sent"]), ("refused", None))
        self.store.allow_send([operation(1)])
        self.assertEqual((self.store.sendable(), self.entry()["code"]), ([operation(1)], None))

    def test_unclear_result_is_checked_again(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.send()
        self.settle("fail", operation(1), "unclear", "Unknown.", unclear=True)
        self.assertEqual(self.store.sendable(), [])
        self.assertIsNotNone(self.entry()["sent"])

    def test_event_read_before_its_create_is_confirmed(self):
        self.store.queue_create(operation(1), HOME, wanted())
        self.send()
        at = ("2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z")
        # Same title and times, but another event: nothing says that ours made it.
        twin = event("twin", *at, title="Hike")
        for name, own in (("transaction", event("assigned", *at, title="Hike", create_id=operation(1))),
                          ("event ID", event(operation(1), *at, title="Hike")),
                          ("series", event("date", *at, title="Hike", series_id=operation(1)))):
            with self.subTest(name):
                self.read(MARCH, event(), twin)
                self.assertEqual(self.titles(), ["Lunch", "Hike", "Hike"])
                self.read(MARCH, event(), twin, own)
                self.assertEqual(self.titles(), ["Lunch", "Hike", "Hike"])
                self.assertIn(self.key("twin"), [each["key"] for each in self.shown()])
        self.settle("finish", operation(1), event("assigned", *at, title="Hike", create_id=operation(1)))
        self.read(MARCH, event(), twin, event("assigned", *at, title="Hike", create_id=operation(1)))
        self.assertEqual(self.titles(), ["Lunch", "Hike", "Hike"])

    def test_view_only_events_and_notes(self):
        self.read(MARCH, event(view_only="other_organizer"), event("e2", notes_view_only="online_meeting"))
        self.refused("view_only", self.delete, operation(1), self.find())
        self.refused("view_only", self.update, operation(2), self.find("e2"), {"notes": "x"})
        self.update(operation(3), self.find("e2"), {"title": "Brunch"})
        self.assertEqual(len(self.store.edits()), 1)

    def test_discard(self):
        self.update(operation(1), self.find(), {"title": "Brunch"})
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
            self.delete(operation(1), self.find())
        else:
            self.update(operation(1), self.find(), {"title": "Brunch"})
        self.send()
        self.settle("conflict", operation(1), theirs)
        self.restart()

    def test_keep_mine_applies_only_my_fields_to_the_shown_version(self):
        self.conflict(self.theirs)
        self.assertEqual(self.store.sendable(), [])
        self.refused("conflict_open", self.update, operation(2), self.find(), {"title": "Other"})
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


class DiscardTest(StoreCase):
    def test_only_an_edit_that_may_have_arrived_needs_a_read(self):
        self.read(MARCH, event())
        for sent in (False, True):
            with self.subTest(sent=sent):
                self.update(operation(1 + sent), self.find(), {"title": "Brunch"})
                if sent:
                    self.send(operation(2))
                    self.settle("try_later", operation(2), "provider_error", "Later.")
                self.settle("discard", operation(1 + sent))
                self.assertEqual((self.titles(), bool(self.store.stale([MARCH]))), (["Lunch"], sent))


class SeriesTest(StoreCase):
    def setUp(self):
        super().setUp()
        dates = [event(f"team-{day}", f"2026-{day}T08:00:00Z", f"2026-{day}T09:00:00Z", series_id="team", title="Team")
                 for day in ("03-02", "03-09")]
        self.read(MARCH, *dates, event())
        self.read(APRIL, event("team-04-06", "2026-04-06T07:00:00Z", "2026-04-06T08:00:00Z", series_id="team", title="Team"))
        self.series = {**self.find("team-03-02"), **event("team", "2026-01-05T08:00:00Z", "2026-01-05T09:00:00Z", title="Team", version="s1"),
                       "key": self.key("team"), "calendar_id": HOME}

    def test_two_dates_of_a_series_can_both_have_an_edit(self):
        self.update(operation(1), self.find("team-03-02"), {"title": "Kickoff"})
        self.delete(operation(2), self.find("team-03-09"))
        self.assertEqual(self.store.sendable(), [operation(1), operation(2)])
        self.update(operation(3), self.find("team-03-02"), {"location": "Bern"})
        self.assertEqual(len(self.store.edits()), 2)

    def states(self, number):
        """Bring the entry into every state in turn, with a restart after each."""
        yield "waiting"
        self.send(operation(number))
        yield "sending"
        self.settle("try_later", operation(number), "offline", "No connection.")
        yield "waiting again"
        with SendLock(self.folder) as lock:
            self.store.claim(operation(number), lock)
            self.store.fail(operation(number), lock, "refused", "No.")
        yield "failed"
        self.store.allow_send([operation(number)])
        self.send(operation(number))
        self.settle("conflict", operation(number), {**self.entry(operation(number))["base"], "version": "9"})
        yield "conflict"

    def test_one_date_shows_the_edit_of_its_series(self):
        self.update(operation(1), self.series, {"title": "All"}, "series")
        found = self.store.current(self.key("team-03-09"))
        self.assertEqual((found["title"], found["entry"]["operation_id"]), ("All", operation(1)))

    def test_a_sent_series_change_is_drawn_until_its_dates_are_read_again(self):
        self.update(operation(1), self.series, {"title": "Everyone"}, "series")
        self.send()
        self.settle("finish", operation(1), {**event("team", "2026-01-05T08:00:00Z", "2026-01-05T09:00:00Z", title="Everyone", version="s2")})
        self.assertEqual((self.titles().count("Everyone"), self.entry()), (3, None))
        self.assertEqual(self.store.stale(["2026-03", "2026-05"]), [(HOME, "2026-03")])
        self.read(MARCH)
        self.assertEqual(self.store.stale(["2026-03", "2026-04"]), [(HOME, "2026-04")])

    def test_a_date_is_found_by_its_series(self):
        key = self.store.series_event(self.find("team-03-09"), self.series)["key"]
        self.assertEqual(self.store.find(self.store.date_of_series(key))["series_id"], "team")
        self.assertIsNone(self.store.date_of_series(self.key()))

    def test_an_edit_of_one_date_excludes_the_whole_series(self):
        self.update(operation(1), self.find("team-03-02"), {"title": "Kickoff"})
        for state in self.states(1):
            with self.subTest(state):
                self.restart()
                self.refused("series_busy", self.update, operation(2), self.series, {"title": "All"}, "series")
                self.refused("series_busy", self.delete, operation(2), self.series, "series")
        self.store.discard(operation(1), self.lock())
        self.update(operation(2), self.series, {"title": "All"}, "series")

    def test_an_edit_of_the_whole_series_excludes_every_date(self):
        self.update(operation(1), self.series, {"title": "All"}, "series")
        for state in self.states(1):
            with self.subTest(state):
                self.restart()
                self.refused("series_busy", self.update, operation(2), self.find("team-03-02"), {"title": "Kickoff"})
                self.refused("series_busy", self.delete, operation(2), self.find("team-03-09"))
        self.store.discard(operation(1), self.lock())
        self.update(operation(2), self.find("team-03-02"), {"title": "Kickoff"})

    def test_an_opened_series_that_changed_since_is_refused(self):
        seen = event_reply(self.series, ZONE)
        self.refused("changed_again", self.store.queue_update, operation(1), self.series["key"], seen,
                     {**seen, "title": "All"}, ZONE, "series", {**self.series, "version": "s2"})

    def test_edits_that_would_exclude_each_other_stay_apart_in_an_added_again_account(self):
        self.update(operation(2), self.find("team-03-02"), {"title": "Kickoff"})
        with SendLock(self.folder) as lock:
            self.store.claim(operation(2), lock)
            self.store.record_sent(operation(2), lock)
        newest = {**ANNA, "goa_id": "account_10"}
        newest_id = account_id(newest)
        self.store.apply_accounts([newest])
        self.add_account(newest)
        self.update(operation(3), {**self.series, "key": model.key(newest_id, "home", "team"),
                                   "calendar_id": model.key(newest_id, "home")}, {"title": "All"}, "series")
        with SendLock(self.folder) as lock:
            self.store.recover(lock)
        self.store.apply_accounts([newest])
        blocked = self.entry(operation(2))
        self.assertEqual((blocked["account_id"], blocked["code"]), (ANNA_ID, "series_busy"))
        self.assertEqual(self.store.sendable(), [operation(3)])
        self.store.discard(operation(3), self.lock())
        self.store.apply_accounts([newest])
        moved = self.entry(operation(2))
        self.assertEqual((moved["account_id"], moved["code"], moved["needs_send"]), (newest_id, None, 1))

    def test_a_created_series_whose_date_already_has_an_edit_keeps_both(self):
        self.store.queue_create(operation(1), HOME, wanted(repeat={"every": "week", "until": None}))
        self.send()
        self.update(operation(2), self.store.find(operation(1)), {"title": "Long hike"})
        # The dates were read before the create was confirmed, and one of them was edited.
        self.read(MARCH, event("hikes-1", "2026-03-12T09:00:00Z", "2026-03-12T10:00:00Z", series_id="hikes", title="Hike"))
        self.update(operation(3), self.find("hikes-1"), {"title": "First hike"})
        self.settle("finish", operation(1), event("hikes", title="Hike"))
        blocked = self.entry()
        self.assertEqual((blocked["state"], blocked["code"], blocked["wanted"]), ("failed", "series_busy", {"title": "Long hike"}))
        self.assertEqual(self.store.sendable(), [operation(3)])
        self.store.allow_send([operation(1)])
        self.assertEqual((self.entry()["state"], self.entry()["code"]), ("failed", "series_busy"))
        self.store.discard(operation(3), self.lock())
        self.store.allow_send([operation(1)])
        self.assertEqual(self.store.sendable(), [operation(1)])

    def test_series_edit_is_drawn_on_every_date_in_the_series_zone(self):
        times = {"all_day": False, "starts": "2026-01-05T09:30:00Z", "ends": "2026-01-05T10:00:00Z", "zone": ZONE}
        self.update(operation(1), self.series, {"title": "Weekly", **times}, "series")
        dates = [each for each in self.shown() if each["entry"]]
        self.assertEqual([(each["title"], each["starts"], each["ends"]) for each in dates],
                         [("Weekly", "2026-03-02T09:30:00Z", "2026-03-02T10:00:00Z"),
                          ("Weekly", "2026-03-09T09:30:00Z", "2026-03-09T10:00:00Z"),
                          ("Weekly", "2026-04-06T08:30:00Z", "2026-04-06T09:00:00Z")])
        self.send()
        self.settle("finish", operation(1), event("team", version="s2"))
        self.assertIn((HOME, MARCH), self.store.unread([MARCH]))
        self.assertIsNone(self.find("team"))

    def test_a_series_reminder_is_drawn_on_every_date(self):
        self.update(operation(1), self.series, {"reminders": [20]}, "series")
        self.assertEqual([each["reminders"] for each in self.shown() if each["title"] == "Team"], [[20]] * 3)

    def test_series_delete_removes_every_date(self):
        self.delete(operation(1), self.series, "series")
        self.assertEqual(self.titles(), ["Team", "Team", "Lunch", "Team"])
        self.send()
        self.settle("finish", operation(1))
        self.assertEqual(self.titles(), ["Lunch"])

    def test_new_series_edited_while_sending_continues_as_a_series(self):
        self.store.queue_create(operation(1), HOME, wanted(repeat={"every": "week", "until": None}))
        self.send()
        self.refused("repeat_fixed", self.update, operation(2), self.store.find(operation(1)), {"repeat": None})
        draft = self.store.find(operation(1))
        self.update(operation(3), draft, {"title": "Long hike"})
        self.settle("finish", operation(1), event("hikes", title="Hike"))
        self.refused("changed_again", self.update, operation(4), draft, {"title": "Short hike"})
        self.refused("changed_again", self.delete, operation(4), draft)
        self.assertEqual((self.entry()["scope"], self.entry()["wanted"]), ("series", {"title": "Long hike"}))
        self.assertIn((HOME, MARCH), self.store.unread([MARCH]))


if __name__ == "__main__":
    unittest.main()
