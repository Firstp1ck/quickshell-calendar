"""Edits on their way from the outbox to the local providers. What counts is what the provider was asked and has."""
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_busctl import account
from helper import event_reply
from locks import SendLock
import model
from store import Store
from sync import Sync
from test_fake_provider import google, graph
from test_sync import ANNA, HOME, OFFICE, WORK, ZONE, SyncCase

GOOGLE, MICROSOFT = "google", "ms_graph"
BOTH = (GOOGLE, MICROSOFT)
CALENDARS = {GOOGLE: ("home", HOME, ANNA), MICROSOFT: ("office", OFFICE, WORK)}
WINDOWS = "W. Europe Standard Time"
MARCH, APRIL = "2026-03", "2026-04"

# Sends like the background sync does, and ends without any cleanup right before or after the request.
SENDER = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from datetime import date
import sync, transport
from goa import Goa
when, write = sys.argv[5], transport.Transport.write
sync.today = lambda: date(2026, 3, 10)
def killed(*arguments, **more):
    if when == "after":
        write(*arguments, **more)
    os._exit(9)
if when != "never":
    transport.Transport.write = killed
print("ready", flush=True)
sys.stdin.readline()
sync.Sync(sys.argv[2], Goa(sys.argv[3]), json.loads(sys.argv[4])).send()
"""


def operation(number):
    return f"{number:032x}"


def fields(**changes):
    return {"title": "Hike", "location": "Rigi", "notes": "Bring water", "all_day": False, "start_date": "2026-03-12",
            "start_time": "09:00", "end_date": "2026-03-12", "end_time": "10:30", "repeat": None, "reminders": None, **changes}


def weekly(until=None):
    limits = {"type": "endDate", "endDate": until} if until else {"type": "noEnd"}
    return {"pattern": {"type": "weekly", "interval": 1}, "range": {**limits, "startDate": "2026-03-04"}}


class SendCase(SyncCase):
    def setUp(self):
        super().setUp()
        self.number = 0

    def check_writes(self):
        """Each test looks at the writes itself."""

    def store(self):
        return Store(self.folder)

    def add(self, provider, title="Lunch", **more):
        """An event of March 10 from 12:00 to 13:00 at the provider."""
        return self.fake.add_event(provider, CALENDARS[provider][0], (google if provider == GOOGLE else graph)(title, **more))

    def add_series(self, provider, zone=WINDOWS, all_day=False, **more):
        """Every Wednesday from March 4 on, from 09:00 to 09:30 or all day."""
        if provider == GOOGLE:
            data = google("Team", "2026-03-04", "2026-03-05") if all_day \
                else google("Team", "2026-03-04T09:00:00+01:00", "2026-03-04T09:30:00+01:00")
            return self.fake.add_event(provider, "home", {**data, "recurrence": ["RRULE:FREQ=WEEKLY"], **more})
        data = graph("Team", "2026-03-04T00:00:00", "2026-03-05T00:00:00", isAllDay=True) if all_day \
            else graph("Team", "2026-03-04T09:00:00", "2026-03-04T09:30:00")
        data["start"]["timeZone"] = data["end"]["timeZone"] = zone
        return self.fake.add_event(provider, "office", {**data, "recurrence": weekly(), **more})

    def key(self, provider, event_id):
        name, _, account_id = CALENDARS[provider]
        return model.key(account_id, name, event_id)

    def dates(self, provider, title="Team", first="2026-03-01", end="2026-05-01"):
        """The stored events with this title, by local day."""
        with self.store() as store:
            found = [each for each in store.range(first, end, ZONE)[0]
                     if each["title"] == title and each["account_id"] == CALENDARS[provider][2]]
        return {model.local_times(each, ZONE)["start_date"]: each for each in found}

    def next_id(self):
        self.number += 1
        return operation(self.number)

    def create(self, provider, **changes):
        operation_id = self.next_id()
        with self.store() as store:
            store.queue_create(operation_id, CALENDARS[provider][1], model.read_fields(fields(**changes), ZONE))
        return operation_id

    def change(self, key, series=None, **changes):
        """Save like the editor does with the event it opened."""
        operation_id = self.next_id()
        with self.store() as store:
            seen = event_reply(series or store.find(key), ZONE)
            store.queue_update(operation_id, key, seen, {**seen, **changes}, ZONE, "series" if series else "event", series)
        return operation_id

    def delete(self, key, series=None):
        operation_id = self.next_id()
        with self.store() as store:
            store.queue_delete(operation_id, key, event_reply(series or store.find(key), ZONE), ZONE,
                               "series" if series else "event", series)
        return operation_id

    def load_series(self, provider, series_id):
        date = next(iter(self.dates(provider).values()))
        account_row = self.account(CALENDARS[provider][2])
        with self.store() as store:
            return store.series_event(date, self.sync.read_series(account_row, CALENDARS[provider][0], series_id))

    def edits(self):
        """State, code and operation of every open edit."""
        with self.store() as store:
            return [(each["entry"]["state"], each["entry"]["code"], each["entry"]["operation"]) for each in store.edits()]

    def entry(self):
        with self.store() as store:
            event, = store.edits()
            return event["entry"]

    def at_provider(self, provider, event_id):
        return self.fake.event(provider, CALENDARS[provider][0], event_id)

    def titles_at(self, provider):
        """The titles of everything that exists at the provider, without the dates of series."""
        name = "summary" if provider == GOOGLE else "subject"
        return sorted(each.data[name] for each in self.fake.providers[provider].calendars[CALENDARS[provider][0]]["events"].values()
                      if not each.deleted)

    def take_writes(self):
        writes, self.fake.writes = self.fake.writes, []
        return [(each["method"], each["status"]) for each in writes]

    def press_send(self):
        with self.store() as store:
            store.allow_send([self.entry()["operation_id"]])

    def confirm_repeat(self, provider, method):
        """A create that may have arrived is not repeated at Microsoft before the user wants it."""
        if (provider, method) == (MICROSOFT, "POST"):
            self.assertEqual(self.edits(), [("failed", "unclear", "create")])
            self.press_send()
            self.sync.send()

    def prepare(self, provider, kind):
        """Queue one edit. Return a function that checks its result at the provider and in the store."""
        name = "summary" if provider == GOOGLE else "subject"
        if kind == "create":
            before = self.titles_at(provider)
            self.create(provider, title=f"Hike {self.number}")
            title = f"Hike {self.number - 1}"
            return lambda: self.assertEqual(self.titles_at(provider), sorted([*before, title]))
        event_id = self.add(provider, f"Old {self.number}")
        self.load(*[(CALENDARS[provider][1], MARCH)])
        if kind == "update":
            self.change(self.key(provider, event_id), title="Brunch")
            return lambda: self.assertEqual(self.at_provider(provider, event_id)[name], "Brunch")
        self.delete(self.key(provider, event_id))
        return lambda: self.assertIsNone(self.at_provider(provider, event_id))

    def each_edit(self):
        """Run a block for every kind of edit on both providers, each with an empty outbox."""
        for provider in BOTH:
            for kind, method in (("create", "POST"), ("update", "PATCH"), ("delete", "DELETE")):
                with self.subTest(provider=provider, kind=kind):
                    check = self.prepare(provider, kind)
                    self.take_writes()
                    yield provider, method, check
                    with self.store() as store:
                        for event in store.edits():
                            with SendLock(self.folder) as lock:
                                store.discard(event["entry"]["operation_id"], lock)


class OneChangeTest(SendCase):
    """One Save makes exactly one change at the provider."""

    def setUp(self):
        super().setUp()
        self.sync.run()

    def test_each_edit_is_sent_once(self):
        for _, method, check in self.each_edit():
            self.sync.send()
            self.assertEqual((self.edits(), len(self.fake.writes), self.fake.writes[0]["method"]), ([], 1, method))
            check()
            self.sync.send()
            self.sync.run()
            self.assertEqual(len(self.fake.writes), 1)
            check()

    def test_a_lost_answer(self):
        for _, method, check in self.each_edit():
            self.fake.fault(method=method, drop=True)
            self.sync.send()
            self.assertEqual((self.edits(), len(self.fake.writes)), ([], 1))
            check()

    def test_a_lost_answer_that_can_only_be_checked_later(self):
        for _, method, check in self.each_edit():
            self.fake.fault(method=method, drop=True)
            # The checks that follow fail as well.
            self.fake.fault(method="GET", status=400, times=2)
            self.sync._send_all()
            self.assertEqual([each[:2] for each in self.edits()], [("waiting", "provider_error")])
            self.fake.faults.clear()
            self.sync.send()
            self.assertEqual((self.edits(), len(self.fake.writes)), ([], 1))
            check()

    def test_an_answer_that_makes_no_sense_or_is_cut(self):
        for fault in ({"reply": {}}, {"cut": 0}):
            for provider, method, check in self.each_edit():
                if method == "DELETE":
                    continue
                self.fake.fault(method=method, **fault)
                self.sync.send()
                self.assertEqual((self.edits(), len(self.fake.writes)), ([], 1))
                check()

    def sender(self, when="never"):
        process = subprocess.Popen([sys.executable, "-c", SENDER, str(ROOT / "quickshell/calendar"), str(self.folder),
                                    self.sync.goa.busctl, json.dumps(self.sync.addresses), when],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(process.wait, 5)
        self.addCleanup(process.kill)
        for stream in (process.stdin, process.stdout):
            self.addCleanup(stream.close)
        self.assertEqual(process.stdout.readline(), "ready\n")
        return process

    def test_a_process_killed_before_or_after_the_request(self):
        for when, arrived in (("before", 0), ("after", 1)):
            for provider, method, check in self.each_edit():
                process = self.sender(when)
                process.stdin.write("\n")
                process.stdin.flush()
                self.assertEqual(process.wait(20), 9)
                self.assertEqual(([each[0] for each in self.edits()], len(self.fake.writes)), (["sending"], arrived))
                self.sync.send()
                if not arrived:
                    self.confirm_repeat(provider, method)
                self.assertEqual((self.edits(), len(self.fake.writes)), ([], 1), when)
                check()

    def test_two_processes_send_at_once(self):
        checks = [check for provider in BOTH for check in [self.prepare(provider, "create")]]
        self.take_writes()
        self.fake.fault(method="POST", delay=0.4, times=2)
        processes = [self.sender(), self.sender()]
        for process in processes:
            process.stdin.write("\n")
            process.stdin.flush()
        self.assertEqual([process.wait(20) for process in processes], [0, 0])
        self.assertEqual((self.edits(), sorted(self.take_writes())), ([], [("POST", 200), ("POST", 201)]))
        for check in checks:
            check()

    def test_an_answer_with_another_status_or_event_settles_nothing(self):
        # None of these did what was asked, although the status says success.
        for status in (202, 206):
            for provider, method, check in self.each_edit():
                self.fake.fault(method=method, status=status)
                self.sync.send()
                self.assertEqual((self.edits(), [each["status"] for each in self.fake.writes][0], len(self.fake.writes)), ([], status, 2))
                check()
        for provider in BOTH:
            other_id = self.add(provider, "Other")
            other = {**self.at_provider(provider, other_id), "transactionId": "other"}
            self.sync.run()
            for kind, method in (("create", "POST"), ("update", "PATCH")):
                with self.subTest(provider=provider, kind=kind):
                    check = self.prepare(provider, kind)
                    self.take_writes()
                    self.fake.fault(method=method, reply=other)
                    self.sync.send()
                    self.assertEqual((self.edits(), len(self.fake.writes)), ([], 1))
                    check()
                    title = "Brunch" if kind == "update" else f"Hike {self.number - 1}"
                    self.assertEqual([len(self.dates(provider, each)) for each in ("Other", title)], [1, 1])

    def test_an_empty_outbox_writes_nothing(self):
        self.add(GOOGLE)
        self.add_series(MICROSOFT)
        for _ in range(2):
            self.sync.run()
            self.sync.send()
            self.load((HOME, "2025-01"), (OFFICE, "2025-01"))
            self.sync = Sync(self.folder, self.sync.goa, self.sync.addresses)
        self.assertEqual(self.fake.writes, [])


class ProblemTest(SendCase):
    def setUp(self):
        super().setUp()
        self.sync.run()

    def test_offline(self):
        addresses = dict(self.sync.addresses)
        for _, _, check in self.each_edit():
            self.sync.addresses.update(dict.fromkeys(addresses, "http://127.0.0.1:1"))
            self.sync.send()
            self.assertEqual([each[:2] for each in self.edits()], [("waiting", "offline")])
            # Nothing can have arrived, so later edits still change the one that waits.
            self.assertIsNone(self.entry()["sent"])
            self.sync.addresses.update(addresses)
            self.sync.send()
            self.assertEqual((self.edits(), len(self.fake.writes)), ([], 1))
            check()

    def test_an_account_that_is_back_is_noticed(self):
        self.create(GOOGLE)
        address, self.sync.addresses[GOOGLE] = self.sync.addresses[GOOGLE], "http://127.0.0.1:1"
        self.assertFalse(self.sync.send())
        self.assertEqual((self.account()["problem"], self.account()["online"]), ("offline", 0))
        self.sync.addresses[GOOGLE] = address
        self.assertTrue(self.sync.send())

    def test_temporary_answers_leave_the_edit_waiting(self):
        for fault in ({"status": 429}, {"status": 503}):
            for provider, method, check in self.each_edit():
                self.fake.fault(method=method, times=2, **fault)
                self.sync.send()
                self.assertEqual([each[:2] for each in self.edits()], [("waiting", "provider_error")])
                self.fake.faults.clear()
                self.sync.send()
                if fault["status"] == 503:
                    self.confirm_repeat(provider, method)
                self.assertEqual(self.edits(), [])
                check()

    def test_a_rate_limit_is_not_a_refusal(self):
        self.create(GOOGLE)
        self.fake.fault(method="POST", status=403, reason="rateLimitExceeded")
        self.sync.send()
        self.assertEqual(self.edits(), [("waiting", "provider_error", "create")])

    def test_a_refused_edit_waits_for_the_user(self):
        for status, code in ((400, "refused"), (403, "no_access")):
            for _, method, check in self.each_edit():
                self.fake.fault(method=method, status=status)
                self.sync.send()
                self.assertEqual([each[:2] for each in self.edits()], [("failed", code)])
                self.sync.run()
                self.assertEqual(len(self.fake.writes), 1)
                with self.store() as store:
                    store.allow_send([self.entry()["operation_id"]])
                self.sync.send()
                self.assertEqual(self.edits(), [])
                check()

    def test_one_refused_edit_does_not_stop_the_others(self):
        for title in ("One", "Two", "Three"):
            self.create(GOOGLE, title=title)
        self.fake.fault(method="POST", status=400)
        self.sync.send()
        self.assertEqual((self.titles_at(GOOGLE), self.edits()), (["Three", "Two"], [("failed", "refused", "create")]))

    def test_lost_access_is_not_a_deletion(self):
        for provider in BOTH:
            for save in (lambda key: self.change(key, title="Brunch"), self.delete):
                with self.subTest(provider=provider):
                    name = CALENDARS[provider][0]
                    event_id = self.add(provider)
                    self.sync.run()
                    save(self.key(provider, event_id))
                    calendar = self.fake.providers[provider].calendars.pop(name)
                    self.take_writes()
                    self.sync.send()
                    self.assertEqual([each[:2] for each in self.edits()], [("failed", "no_access")])
                    self.fake.providers[provider].calendars[name] = calendar
                    self.assertIsNotNone(self.at_provider(provider, event_id))
                    with self.store() as store, SendLock(self.folder) as lock:
                        store.discard(self.entry()["operation_id"], lock)

    def test_an_expired_token_is_renewed_and_the_edit_sent_once(self):
        self.goa(account("account_1", token_after_ensure="marker-token-2"), account("account_2", MICROSOFT))
        self.fake.tokens = {"marker-token-2"}
        self.create(GOOGLE)
        self.sync.send()
        self.assertEqual((self.edits(), self.take_writes(), self.titles_at(GOOGLE)), ([], [("POST", 401), ("POST", 200)], ["Hike"]))

    def test_a_missing_sign_in_keeps_the_edit(self):
        self.goa(account("account_1", token_error=True, attention=True), account("account_2", MICROSOFT))
        self.create(GOOGLE)
        self.create(MICROSOFT)
        self.sync.send()
        self.assertEqual((self.edits(), self.titles_at(MICROSOFT)), ([("waiting", None, "create")], ["Hike"]))
        self.assertEqual(self.account()["problem"], "sign_in_needed")

    def test_nothing_is_sent_with_the_account_of_someone_else(self):
        self.create(GOOGLE)
        self.goa(account("account_1", identity="tim@example.com"), account("account_2", MICROSOFT))
        self.sync.send()
        self.assertEqual((self.edits(), self.fake.writes), ([("waiting", None, "create")], []))

    def test_a_switched_off_account_sends_nothing(self):
        self.create(GOOGLE)
        with self.store() as store, SendLock(self.folder) as lock:
            store.set_account_enabled(ANNA, False, lock)
        self.sync.run()
        self.assertEqual((self.edits(), self.fake.writes), ([("waiting", None, "create")], []))

    def during(self, method, change):
        """Send, and make a change while the provider holds back its answer."""
        self.take_writes()
        self.fake.fault(method=method, delay=0.5)
        thread = threading.Thread(target=self.sync.send, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not self.fake.writes and time.monotonic() < deadline:
            time.sleep(0.01)
        change()
        thread.join(20)
        self.assertFalse(thread.is_alive())

    def test_an_account_removed_during_a_send(self):
        self.create(GOOGLE, title="One")
        self.create(GOOGLE, title="Two")

        def remove():
            with self.store() as store:
                store.apply_accounts([])
        self.during("POST", remove)
        # The first one had left already. Its result counts, and the second one stays.
        self.assertEqual((self.titles_at(GOOGLE), self.edits()), (["One"], [("waiting", None, "create")]))

    def test_an_edit_during_a_send_follows_it(self):
        event_id = self.add(GOOGLE)
        self.sync.run()
        key = self.key(GOOGLE, event_id)
        self.change(key, title="Brunch")
        self.during("PATCH", lambda: self.change(key, title="Dinner", location="Bern"))
        shown = self.at_provider(GOOGLE, event_id)
        self.assertEqual((self.edits(), shown["summary"], shown["location"]), ([], "Dinner", "Bern"))
        self.assertEqual([each["body"] for each in self.fake.writes], [{"summary": "Brunch"}, {"summary": "Dinner", "location": "Bern"}])

    def test_a_new_event_deleted_or_changed_during_its_send(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                key = self.create(provider)
                self.during("POST", lambda: self.change(key, title="Walk"))
                self.assertEqual((self.edits(), self.titles_at(provider)), ([], ["Walk"]))
                self.assertEqual([each["method"] for each in self.fake.writes], ["POST", "PATCH"])
                with self.store() as store:
                    self.assertEqual(store.find(key)["title"], "Walk")
                self.delete(key)
                self.sync.send()
                key = self.create(provider)
                self.during("POST", lambda: self.delete(key))
                self.assertEqual((self.edits(), self.titles_at(provider)), ([], []))

    def lost(self, provider, **changes):
        """A create whose request may have arrived, while its lookup failed too. Return its key."""
        key = self.create(provider, **changes)
        self.fake.fault(method="POST", status=503)
        self.fake.fault(method="GET", status=400)
        self.sync._send_all()
        self.assertEqual(self.edits(), [("waiting", "provider_error", "create")])
        return key

    def test_a_deleted_new_event_that_arrives_late(self):
        for provider in BOTH:
            with self.subTest(provider=provider), patch("transport.Transport.timeout", 0.5):
                self.take_writes()
                key = self.create(provider)
                self.fake.fault(method="POST", delay=1.2)
                thread = threading.Thread(target=self.sync.send, daemon=True)
                thread.start()
                self.until(lambda: self.fake.writes)
                self.delete(key)
                thread.join(20)
                self.assertEqual((self.edits(), self.titles_at(provider)), ([("waiting", "provider_error", "create")], []))
                self.until(lambda: self.titles_at(provider))
                self.sync.send()
                self.assertEqual((self.edits(), self.titles_at(provider)), ([], []))
                self.assertEqual([each["method"] for each in self.fake.writes], ["POST", "DELETE"])

    def test_a_deleted_new_event_that_never_arrives_is_settled_after_ten_minutes(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                self.take_writes()
                key = self.lost(provider)
                self.delete(key)
                left = model.instant(self.entry()["sent_at"])
                for minutes, open_edits in ((0, 1), (9, 1), (10, 0)):
                    with patch("model.now", return_value=model.utc_text(left + timedelta(minutes=minutes))):
                        self.sync.send()
                    self.assertEqual(len(self.edits()), open_edits, minutes)
                self.assertEqual(len(self.fake.writes), 1)

    def test_a_deleted_new_event_whose_request_was_surely_refused(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                key = self.create(provider)
                self.fake.fault(method="POST", status=429)
                self.sync.send()
                self.delete(key)
                self.assertEqual(self.edits(), [])

    def test_a_refused_repeat_does_not_forget_the_first_request(self):
        for status, state in ((429, ("waiting", "provider_error", "create")), (400, ("failed", "refused", "create"))):
            with self.subTest(status=status):
                key = self.lost(GOOGLE)
                self.fake.fault(method="POST", status=status)
                self.sync.send()
                self.assertEqual(self.edits(), [state])
                self.delete(key)
                self.assertEqual(len(self.edits()), 1)
                self.press_discard()

    def test_one_permission_allows_one_repeat(self):
        self.lost(MICROSOFT)
        self.sync.send()
        self.press_send()
        self.fake.fault(method="GET")
        self.fake.fault(method="POST", status=503)
        self.fake.fault(method="GET", status=400)
        self.sync.send()
        self.assertEqual(self.edits(), [("waiting", "provider_error", "create")])
        self.sync.send()
        self.assertEqual((self.edits(), len(self.fake.writes)), ([("failed", "unclear", "create")], 2))

    def test_a_lookup_right_after_the_repeat_does_not_repeat_again(self):
        self.lost(MICROSOFT)
        self.sync.send()
        self.press_send()
        self.fake.fault(method="POST", status=503)
        for state in ("waiting", "provider_error"), ("failed", "unclear"):
            self.sync.send()
            self.assertEqual((self.edits(), len(self.fake.writes)), ([(*state, "create")], 2))

    def test_a_delete_before_the_repeat_leaves(self):
        key = self.lost(GOOGLE)
        self.take_writes()
        self.before_recording(lambda: self.delete(key))
        self.assertEqual((self.edits(), self.fake.writes), ([("waiting", "provider_error", "create")], []))

    def test_a_repeat_has_the_same_content_as_the_first_request(self):
        key = self.lost(GOOGLE)
        self.change(key, title="Walk")
        self.sync.send()
        self.assertEqual([each["body"]["summary"] for each in self.fake.writes], ["Hike", "Hike", "Walk"])
        self.assertEqual((self.edits(), self.titles_at(GOOGLE)), ([], ["Walk"]))

    def test_only_the_user_repeats_an_unclear_create_at_microsoft(self):
        self.create(MICROSOFT)
        self.fake.fault(method="POST", drop=True)
        self.fake.fault(method="GET", status=400)
        self.sync._send_all()
        event_id = next(iter(self.fake.providers[MICROSOFT].calendars["office"]["events"]))
        self.fake.change_event(MICROSOFT, "office", event_id, None)
        for _ in range(2):
            self.sync.send()
            self.assertEqual((self.edits(), len(self.fake.writes)), ([("failed", "unclear", "create")], 1))
        self.press_send()
        # A lookup that fails does not use up the user's decision.
        self.fake.fault(method="GET", status=400)
        self.sync._send_all()
        self.assertEqual((self.edits()[0][0], len(self.fake.writes)), ("waiting", 1))
        self.sync.send()
        self.assertEqual((self.edits(), self.take_writes(), self.titles_at(MICROSOFT)), ([], [("POST", 201), ("POST", 201)], ["Hike"]))

    def test_an_unclear_create_that_is_there_is_not_repeated(self):
        self.lost(MICROSOFT)
        self.sync.send()
        self.assertEqual(self.edits(), [("failed", "unclear", "create")])
        self.fake.add_event(MICROSOFT, "office", {**graph("Hike", "2026-03-12T09:00:00", "2026-03-12T10:30:00"),
                                                  "transactionId": self.entry()["create_id"]})
        self.press_send()
        self.sync.send()
        self.assertEqual((self.edits(), len(self.fake.writes)), ([], 1))

    def test_an_update_that_becomes_a_delete_is_checked_as_a_delete(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                event_id = self.add(provider)
                self.sync.run()
                key = self.key(provider, event_id)
                self.change(key, title="Brunch")
                self.take_writes()

                def change():
                    self.fake.change_event(provider, CALENDARS[provider][0], event_id,
                                           {"summary" if provider == GOOGLE else "subject": "Lunch with Tim"})
                    self.delete(key)
                self.before_recording(change)
                self.assertEqual(self.edits(), [("conflict", None, "delete")])
                self.assertEqual(self.take_writes(), [("DELETE", 412)] if provider == GOOGLE else [])
                self.press_discard()

    def before_recording(self, change):
        """Send, and make a change right before the request is noted as sent."""
        record, todo = Store.record_sent, [change]

        def late(store, *arguments):
            if todo:
                todo.pop()()
            return record(store, *arguments)
        with patch.object(Store, "record_sent", late):
            self.sync.send()

    def until(self, reached):
        deadline = time.monotonic() + 10
        while not reached():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

    def press_discard(self):
        with self.store() as store, SendLock(self.folder) as lock:
            store.discard(self.entry()["operation_id"], lock)

    def test_a_new_event_deleted_elsewhere_before_its_answer_was_seen(self):
        create = self.create(GOOGLE)
        self.fake.fault(method="POST", drop=True)
        self.fake.fault(method="GET", status=400)
        self.sync._send_all()
        self.fake.change_event(GOOGLE, "home", create, None)
        self.sync.send()
        self.assertEqual(self.edits(), [("failed", "unclear", "create")])
        self.sync.run()
        self.assertEqual(len(self.fake.writes), 1)
        self.delete(create)
        self.sync.send()
        self.assertEqual((self.edits(), self.titles_at(GOOGLE)), ([], []))


if __name__ == "__main__":
    unittest.main()
