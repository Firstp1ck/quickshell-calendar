from datetime import date
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_busctl import account, write_state
from fake_provider import FakeProvider
from goa import Goa
from helper import event_reply
from locks import SendLock
import model
from store import Store
from sync import Access, Replaced, Sync, background_months
from test_fake_provider import google, graph

ZONE = "Europe/Zurich"
ANNA = model.key("account_1", "google", "anna@example.com")
WORK = model.key("account_2", "ms_graph", "anna@example.com")
HOME, CLUB, OFFICE = model.key(ANNA, "home"), model.key(ANNA, "club"), model.key(WORK, "office")
WEEKLY = {"pattern": {"type": "weekly", "interval": 1}, "range": {"type": "noEnd", "startDate": "2026-03-04"}}


class SyncCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "goa.json"
        self.folder = Path(folder.name) / "data"
        for change in (patch.dict(os.environ, FAKE_BUSCTL_STATE=str(self.state), TZ=ZONE),
                       patch("sync.today", return_value=date(2026, 3, 10)), patch("sys.stderr")):
            change.start()
            self.addCleanup(change.stop)
        self.fake = self.enterContext(FakeProvider())
        self.fake.add_calendar("google", "home", "Home", main=True)
        self.fake.add_calendar("google", "club", "Club", writable=False)
        self.fake.add_calendar("ms_graph", "office", "Office", main=True)
        self.goa(account("account_1"), account("account_2", "ms_graph"))
        addresses = {"google": self.fake.google, "ms_graph": self.fake.microsoft}
        self.sync = Sync(self.folder, Goa(str(ROOT / "tests/fake_busctl.py")), addresses)
        self.addCleanup(self.check_writes)

    def check_writes(self):
        """Without an edit, nothing may ever be sent."""
        self.assertEqual(self.fake.writes, [])

    def goa(self, *accounts, **more):
        write_state(self.state, accounts, **more)

    def calls(self, method):
        return sum(method in line for line in Path(f"{self.state}.calls").read_text().splitlines())

    def titles(self, first="2026-03-01", end="2026-04-01"):
        with Store(self.folder) as store:
            events, coverage = store.range(first, end, ZONE)
        self.complete = coverage["complete"]
        return sorted(each["title"] for each in events)

    def account(self, account_id=ANNA):
        with Store(self.folder) as store:
            return next(each for each in store.accounts() if each["id"] == account_id)

    def event_reads(self):
        return [each for each in self.fake.requests if each["path"].endswith(("/events", "/calendarView"))]

    def during_a_slow_read(self, path, change):
        """Run a pass, and make a change while the provider holds back its answer for `path`."""
        self.fake.requests.clear()
        self.fake.fault(delay=0.6, path=path)
        thread = threading.Thread(target=self.sync.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not any(path in each["path"] for each in self.fake.requests) and time.monotonic() < deadline:
            time.sleep(0.01)
        change()
        thread.join(20)
        self.assertFalse(thread.is_alive())

    def load(self, *needed):
        due, _ = self.sync.claim(needed)
        self.sync.load(due)
        return due


class PassTest(SyncCase):
    def test_background_months(self):
        self.assertEqual(background_months(date(2026, 12, 31)),
                         ["2026-11", "2026-12", "2027-01", "2027-02", "2027-03", "2027-04", "2027-05", "2027-06"])
        self.assertEqual(background_months(date(2026, 1, 1))[0], "2025-12")

    def test_every_calendar_is_read_with_one_range(self):
        self.fake.add_event("google", "home", google("Lunch"))
        self.fake.add_event("google", "club", google("Match", "2026-08-14", "2026-08-15"))
        self.fake.add_event("ms_graph", "office", graph("Review", "2026-02-03T09:00:00", "2026-02-03T10:00:00"))
        self.sync.run()
        self.assertEqual(self.titles("2026-02-01", "2026-10-01"), ["Lunch", "Match", "Review"])
        self.assertTrue(self.complete)
        self.assertEqual(len(self.event_reads()), 3)
        self.assertEqual({tuple(each["query"].get(name) for name in ("timeMin", "timeMax")) for each in self.event_reads()},
                         {("2026-01-31T00:00:00Z", "2026-10-02T00:00:00Z"), (None, None)})
        self.assertEqual(self.calls("GetAccessToken"), 2)
        for each in (ANNA, WORK):
            self.assertEqual(self.account(each)["problem"], None)
            self.assertIsNotNone(self.account(each)["synced_at"])

    def test_deleted_and_renamed_things_follow(self):
        lunch = self.fake.add_event("google", "home", google("Lunch"))
        self.fake.add_event("google", "club", google("Match"))
        self.sync.run()
        self.fake.change_event("google", "home", lunch, None)
        self.fake.remove_calendar("google", "club")
        self.sync.run()
        self.assertEqual(self.titles(), [])
        with Store(self.folder) as store:
            self.assertEqual({each["id"] for each in store.calendars()}, {HOME, OFFICE})

    def test_a_refused_calendar_does_not_stop_the_others(self):
        self.fake.add_event("google", "home", google("Lunch"))
        self.fake.add_event("google", "club", google("Match"))
        self.fake.fault(status=403, path="/calendars/club")
        self.sync.run()
        self.assertEqual((self.titles(), self.complete), (["Lunch"], False))
        self.assertEqual((self.account()["problem"], self.account()["synced_at"]), ("no_access", None))
        self.assertIsNone(self.account(WORK)["problem"])
        self.sync.run()
        self.assertEqual((self.titles(), self.complete, self.account()["problem"]), (["Lunch", "Match"], True, None))

    def test_a_page_that_fails_in_the_middle_changes_nothing(self):
        lunch = self.fake.add_event("google", "home", google("Lunch"))
        self.sync.run()
        self.fake.change_event("google", "home", lunch, {"summary": "Brunch"})
        self.fake.add_event("google", "home", google("Dinner"))
        self.fake.page_size = 1
        self.fake.fault(path="/calendars/home")
        self.fake.fault(status=400, path="/calendars/home")
        self.sync.run()
        self.assertEqual((self.titles(), self.account()["problem"]), (["Lunch"], "provider_error"))
        self.sync.run()
        self.assertEqual((self.titles(), self.account()["problem"]), (["Brunch", "Dinner"], None))

    def test_a_slow_calendar_is_given_up(self):
        self.fake.add_event("google", "home", google("Lunch"))
        self.fake.add_event("google", "club", google("Match"))
        self.fake.fault(delay=2, path="/calendars/club")
        with patch("transport.Transport.timeout", 0.5):
            self.sync.run()
        self.assertEqual((self.titles(), self.account()["problem"]), (["Lunch"], "provider_error"))

    def test_unexpected_answers_change_nothing(self):
        for day in (10, 11):
            self.fake.add_event("ms_graph", "office", graph("Review", f"2026-03-{day}T09:00:00", f"2026-03-{day}T10:00:00"))
        self.sync.run()
        self.fake.page_size = 1
        for path in ("/me/calendars", "/calendarView"):
            for faults in ([{"reply": {}}], [{}, {"reply": {}}], [{"reply": {"value": None}}], [{"reply": {"value": [], "@odata.nextLink": 0}}], [{"cut": 0}], [{}, {"cut": 0}]):
                with self.subTest(path=path, faults=faults):
                    if path == "/me/calendars":
                        self.fake.add_calendar("ms_graph", "second", "Second")
                    for fault in faults:
                        self.fake.fault(path=path, **fault)
                    self.sync.run()
                    self.assertEqual(self.fake.faults, [])
                    self.assertEqual((self.titles(), self.account(WORK)["problem"]), (["Review", "Review"], "provider_error"))

    def test_page_limit_is_reported(self):
        for day in range(10, 13):
            self.fake.add_event("google", "home", google(start=f"2026-03-{day}", end=f"2026-03-{day + 1}"))
        self.sync.run()
        self.fake.page_size = 1
        with patch("transport.MAX_PAGES", 2):
            self.sync.run()
        self.assertEqual((len(self.titles()), self.account()["problem"]), (3, "incomplete"))


class AccessTest(SyncCase):
    def refused(self, **changes):
        """Sync while the provider refuses the token of the only account."""
        self.goa(account("account_1", **changes))
        self.fake.tokens = {"marker-token-2"}
        self.sync.run()
        return self.account()["problem"], bool(self.account()["attention"])

    def test_each_outcome_of_a_401(self):
        self.fake.add_event("google", "home", google("Lunch"))
        self.sync.run()
        self.assertEqual(self.refused(attention_after_ensure=True), ("sign_in_needed", True))
        self.assertEqual(self.refused(), ("provider_error", False))
        self.assertEqual((self.titles(), self.complete), (["Lunch"], True))
        self.assertEqual(self.refused(token_after_ensure="marker-token-2"), (None, False))

    def test_a_refused_new_token_needs_a_sign_in(self):
        self.fake.add_event("google", "home", google("Lunch"))
        self.sync.run()
        self.fake.requests.clear()
        calendars = self.fake.providers["google"].handle

        def expire(*request):
            answer = calendars(*request)
            self.fake.tokens = set()
            return answer
        self.fake.providers["google"].handle = expire
        with patch("sync.AT_ONCE", 1):
            self.assertEqual(self.refused(token="marker-token-2", token_after_ensure="marker-token-3"), ("sign_in_needed", True))
        # The list of calendars, and one calendar with its one replay. The other calendar is not tried.
        self.assertEqual([each["status"] for each in self.fake.requests], [200, 401, 401])
        self.assertEqual((self.titles(), self.calls("EnsureCredentials")), (["Lunch"], 1))

    def test_nothing_is_read_with_the_token_of_another_identity(self):
        self.fake.add_event("google", "home", google("Lunch"))
        self.sync.run()
        before = self.account()
        for month, other in (("2025-03", {"identity": "tim@example.com"}), ("2025-04", {"provider": "ms_graph"})):
            with self.subTest(**other):
                self.fake.requests.clear()
                self.goa(account("account_1", **other))
                self.load((HOME, month))
                self.assertEqual(self.fake.requests, [])
                self.assertEqual((self.account(), self.titles()), (before, ["Lunch"]))
                # The window would otherwise ask again after each try.
                self.assertEqual(self.sync.claim([(HOME, month)]), ([], False))

    def test_the_identity_is_checked_again_for_a_new_token(self):
        self.goa(account("account_1", identity="tim@example.com", token_after_ensure="marker-token-2"))
        access = Access(self.sync.goa, {"id": ANNA, "goa_id": "account_1", "provider": "google"})
        access.current = "marker-token-1"
        with self.assertRaises(Replaced):
            access.renew("marker-token-1")
        with self.assertRaises(Replaced):
            access.token()

    def test_any_answer_counts_as_a_connection(self):
        def online():
            with Store(self.folder) as store:
                return next(each["online"] for each in store.accounts() if each["id"] == ANNA)
        self.sync.run()
        self.assertEqual(online(), 1)
        self.goa(account("account_1", token_error=True))
        self.sync.run()
        self.assertEqual((self.account()["problem"], online()), ("offline", 0))
        self.goa(account("account_1", token_error=True, attention_after_ensure=True))
        self.sync.run()
        self.assertEqual((self.account()["problem"], online()), ("sign_in_needed", None))
        self.goa(account("account_1", token_after_ensure="marker-token-3"))
        self.fake.tokens = set()
        self.sync.run()
        self.assertEqual((self.account()["problem"], online()), ("sign_in_needed", 1))
        self.fake.tokens = {"marker-token-1"}
        self.goa(account("account_1"))
        self.fake.fault(status=400, path="calendarList")
        self.sync.run()
        self.assertEqual((self.account()["problem"], online()), ("provider_error", 1))

    def test_stopping_reports_no_problem(self):
        self.sync.run()
        before = self.account()
        self.goa(account("account_1"), delay=20)
        timer = threading.Timer(0.5, lambda: (self.sync.stop.set(), self.sync.goa.close()))
        timer.start()
        self.addCleanup(timer.join, 5)
        self.load((HOME, "2025-03"))
        self.assertEqual(self.account(), before)

    def test_a_token_that_expires_between_requests_is_renewed_once(self):
        self.goa(account("account_1", token_after_ensure="marker-token-2"))
        calendars = self.fake.providers["google"].handle

        def expire(*request):
            answer = calendars(*request)
            self.fake.tokens = {"marker-token-2"}
            return answer
        self.fake.providers["google"].handle = expire
        self.sync.run()
        self.assertIsNone(self.account()["problem"])
        self.assertEqual(self.calls("EnsureCredentials"), 1)

    def test_requests_that_share_a_refused_token_renew_it_once(self):
        self.goa(account("account_1", token_after_ensure="marker-token-2"))
        access = Access(self.sync.goa, {"id": ANNA, "goa_id": "account_1", "provider": "google"})
        refused = access.token()
        access.renew(refused)
        access.renew(refused)
        self.assertEqual((access.token(), self.calls("EnsureCredentials")), ("marker-token-2", 1))

    def test_no_token(self):
        self.goa(account("account_1", token_error=True), account("account_2", "ms_graph", token_error=True, ensure_error=True,
                                                                 attention_after_ensure=True))
        self.sync.run()
        self.assertEqual([self.account(each)["problem"] for each in (ANNA, WORK)], ["offline", "sign_in_needed"])
        self.assertEqual(self.fake.requests, [])

    def test_offline_keeps_everything(self):
        self.fake.add_event("google", "home", google("Lunch"))
        self.sync.run()
        before = self.account()["synced_at"]
        self.sync.addresses = {"google": "http://127.0.0.1:1", "ms_graph": "http://127.0.0.1:1"}
        self.sync.run()
        self.assertEqual((self.titles(), self.account()["problem"], self.account()["synced_at"]), (["Lunch"], "offline", before))

    def test_unreachable_goa_keeps_the_accounts(self):
        self.fake.add_event("google", "home", google("Lunch"))
        self.sync.run()
        self.goa(available=False)
        self.sync.run()
        self.assertEqual((self.titles(), self.account()["state"], self.account()["problem"]), (["Lunch"], "active", "offline"))


class ChangeDuringReadTest(SyncCase):
    def setUp(self):
        super().setUp()
        self.lunch = self.fake.add_event("google", "home", google("Lunch"))
        self.sync.run()

    def switch(self, enabled):
        with Store(self.folder) as store, SendLock(self.folder, 5) as lock:
            store.set_account_enabled(ANNA, enabled, lock)

    def test_switching_the_account_off(self):
        for path in ("/users/me/calendarList", "/calendars/home/events"):
            with self.subTest(path=path):
                self.switch(True)
                before = self.account()["synced_at"]
                with patch("model.now", return_value="2030-01-01T00:00:00Z"):
                    self.during_a_slow_read(path, lambda: self.switch(False))
                self.assertEqual((self.titles(), self.account()["state"]), ([], "off"))
                self.assertEqual((self.account()["problem"], self.account()["synced_at"]), (None, before))

    def test_a_save_makes_the_read_start_again(self):
        def save():
            with Store(self.folder) as store:
                key = model.key(ANNA, "home", self.lunch)
                seen = event_reply(store.find(key), ZONE)
                store.queue_update("1" * 32, key, seen, {**seen, "title": "Brunch"}, ZONE)
            self.fake.change_event("google", "home", self.lunch, {"location": "Bern"})
        self.during_a_slow_read("/calendars/home/events", save)
        self.assertEqual(len([each for each in self.event_reads() if "/home/" in each["path"]]), 2)
        with Store(self.folder) as store:
            event, = store.edits()
        self.assertEqual((event["title"], event["location"], event["entry"]["state"]), ("Brunch", "Bern", "waiting"))
        self.assertIsNone(self.account()["problem"])


class MonthTest(SyncCase):
    def setUp(self):
        super().setUp()
        self.sync.run()
        self.fake.requests.clear()

    def test_an_event_across_a_month_border_that_moves(self):
        trip = self.fake.add_event("google", "home", google("Trip", "2025-05-31T22:00:00+02:00", "2025-06-01T04:00:00+02:00"))
        self.load((HOME, "2025-05"))
        self.load((HOME, "2025-06"))
        self.assertEqual((self.titles("2025-05-01", "2025-06-01"), self.titles("2025-06-01", "2025-07-01")), (["Trip"], ["Trip"]))
        self.fake.change_event("google", "home", trip, {"start": {"dateTime": "2025-06-10T10:00:00+02:00"},
                                                        "end": {"dateTime": "2025-06-10T11:00:00+02:00"}})
        self.load((HOME, "2025-06"))
        self.assertEqual((self.titles("2025-05-01", "2025-06-01"), self.titles("2025-06-01", "2025-07-01")), ([], ["Trip"]))
        with Store(self.folder) as store:
            self.assertIn((HOME, "2025-05"), store.unread(["2025-05"]))

    def test_an_event_that_left_is_gone_from_every_month(self):
        later = {"start": {"dateTime": "2025-06-10T10:00:00+02:00"}, "end": {"dateTime": "2025-06-10T11:00:00+02:00"}}
        # When only June was read before, nothing but its dates tells that the event touches May too.
        for known in (["2025-06"], ["2025-05", "2025-06"]):
            for change, june in ((None, []), (later, ["Trip"])):
                with self.subTest(known=known, change=change):
                    trip = self.fake.add_event("google", "home", google("Trip", "2025-05-31T22:00:00+02:00", "2025-06-01T04:00:00+02:00"))
                    for month in known:
                        self.load((HOME, month))
                    self.assertEqual(self.titles("2025-06-01", "2025-06-02"), ["Trip"])
                    self.fake.change_event("google", "home", trip, change)
                    self.load((HOME, "2025-05"))
                    self.assertEqual(self.titles("2025-05-01", "2025-07-01"), [])
                    with Store(self.folder) as store:
                        self.assertEqual([each for each in store.unread(["2025-05", "2025-06"]) if each[0] == HOME], [(HOME, "2025-06")])
                    self.load((HOME, "2025-06"))
                    self.assertEqual(self.titles("2025-05-01", "2025-07-01"), june)
                    if change:
                        self.fake.change_event("google", "home", trip, None)

    def test_local_days_at_the_border_and_clock_changes(self):
        # In Zurich these are the first and the last minutes of the month, but not in UTC.
        for title, start in (("First", "2025-03-01T00:00:00+01:00"), ("Last", "2025-03-31T23:30:00+02:00"),
                             ("Before", "2025-02-28T23:30:00+01:00"), ("Night", "2025-03-30T03:00:00+02:00")):
            self.fake.add_event("google", "home", google(title, start, start.replace(":00+", ":10+")))
        self.load((HOME, "2025-03"))
        self.assertEqual(self.titles("2025-03-01", "2025-04-01"), ["First", "Last", "Night"])
        with Store(self.folder) as store:
            night = next(each for each in store.range("2025-03-30", "2025-03-31", ZONE)[0])
        self.assertEqual(model.local_times(night, ZONE)["start_time"], "03:00")

    def test_months_of_one_calendar_share_a_request(self):
        self.load((HOME, "2025-03"), (HOME, "2025-05"), (OFFICE, "2025-03"))
        self.assertEqual(sorted(each["path"].rsplit("/", 1)[1] for each in self.event_reads()), ["calendarView", "events"])
        with Store(self.folder) as store:
            self.assertEqual([each for each in store.unread(["2025-03", "2025-04", "2025-05"]) if each[0] == HOME], [])

    def test_months_being_read_or_just_failed_are_not_asked_for_again(self):
        due, loading = self.sync.claim([(HOME, "2025-03")])
        self.assertEqual((due, loading), ([(HOME, "2025-03")], True))
        self.assertEqual(self.sync.claim([(HOME, "2025-03")]), ([], True))
        self.fake.fault(status=404, path="/events")
        self.sync.load(due)
        self.assertEqual(self.sync.claim([(HOME, "2025-03")]), ([], False))
        with patch("sync.FAILED_SECONDS", 0):
            self.assertEqual(self.sync.claim([(HOME, "2025-03")])[1], True)
        self.sync.load([(HOME, "2025-03")])
        self.fake.fault(status=404, path="/events")
        self.load((HOME, "2025-04"))
        self.sync.run()
        self.assertEqual(self.sync.claim([(HOME, "2025-04")]), ([(HOME, "2025-04")], True))

    def test_many_months_at_once_do_not_outdate_each_other(self):
        months = [f"2024-{month:02}" for month in range(1, 9)]
        self.fake.fault(delay=0.05, times=8)
        threads = [threading.Thread(target=self.load, args=((HOME, month),), daemon=True) for month in months]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        with Store(self.folder) as store:
            self.assertEqual([each for each in store.unread(months) if each[0] == HOME], [])
        self.assertEqual(len(self.event_reads()), 8)

    def test_a_connection_that_is_back_is_noticed(self):
        address = self.sync.addresses["google"]
        self.sync.addresses["google"] = "http://127.0.0.1:1"
        self.load((HOME, "2025-03"))
        self.assertEqual(self.account()["problem"], "offline")
        self.sync.addresses["google"] = address
        self.assertTrue(self.sync.load(self.sync.claim([(HOME, "2025-04")])[0]))
        # A refusal is an answer too.
        for month, status in (("2025-05", 403), ("2025-06", 400)):
            self.fake.fault(status=status, path="/events")
            self.assertTrue(self.sync.load(self.sync.claim([(HOME, month)])[0]), status)

    def test_a_new_series_without_an_answer_is_shown_once(self):
        create = "a" * 32
        with Store(self.folder) as store, SendLock(self.folder) as lock:
            wanted = {"title": "Course", "location": "", "notes": "", "all_day": False, "starts": "2026-03-04T17:00:00Z",
                      "ends": "2026-03-04T18:00:00Z", "zone": ZONE, "repeat": {"every": "week", "until": None}}
            store.queue_create(create, OFFICE, wanted)
            store.claim(create, lock)
            store.record_sent(create, lock)
            store.try_later(create, lock, "offline", "No connection.")
        course = lambda title, **more: self.fake.add_event("ms_graph", "office", graph(
            title, "2026-03-04T18:00:00", "2026-03-04T19:00:00", recurrence=WEEKLY, **more))
        course("Course", transactionId=create)
        course("Other", transactionId="other")
        self.load((OFFICE, "2026-03"))
        # The waiting edit stands for its series, whose dates Graph sends without the transactionId.
        self.assertEqual(self.titles(), ["Course", *["Other"] * 4])


if __name__ == "__main__":
    unittest.main()
