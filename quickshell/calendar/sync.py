"""Reading accounts, calendars and events into the store. Nothing here writes to a provider."""
from collections import defaultdict
from datetime import datetime
import sys
import threading
import time
import google
from goa import GoaError, SignInNeeded
from hostenv import CertificateError
from locks import Busy
import microsoft
import model
from store import Outdated, Store
from transport import AT_ONCE, ProviderError, Stopped, Transport

ADDRESSES = {"google": google.ADDRESS, "ms_graph": microsoft.ADDRESS}
PROVIDERS = {"google": google.Google, "ms_graph": microsoft.Microsoft}
MONTHS_BACK, MONTHS_AHEAD = 1, 6
# How often a result is read again because an edit or another read came in between.
READ_TRIES = 3
# After a failure, viewing the same month again does not ask the provider again for this long.
FAILED_SECONDS = 120
# An account shows its worst problem. The first two stop every calendar of the account.
PROBLEM_ORDER = ("sign_in_needed", "offline", "no_certificates", "no_access", "provider_error", "incomplete")
WHOLE_ACCOUNT = PROBLEM_ORDER[:2]
# The account was switched off or the program is ending, so there is nothing to report.
DROPPED = "dropped"


def today():
    return datetime.now(model.zone_info(model.local_zone())).date()


def background_months(day):
    current = day.year * 12 + day.month - 1
    return [f"{month // 12:04}-{month % 12 + 1:02}" for month in range(current - MONTHS_BACK, current + MONTHS_AHEAD + 1)]


class Access:
    """One token for one account and pass, kept in memory only. After a failure GOA is not asked again."""

    def __init__(self, goa, goa_id):
        self.goa = goa
        self.goa_id = goa_id
        self.lock = threading.Lock()
        self.current = self.problem = None

    def token(self):
        with self.lock:
            if self.current is None:
                self._ask(self.goa.token, self.goa_id)
            return self.current

    def renew(self, refused):
        """Replace a token after a 401, once for all requests that used it."""
        with self.lock:
            if self.current == refused:
                self.current = None
                self._ask(self.goa.token_after_refusal, self.goa_id, refused)

    def _ask(self, call, *arguments):
        if self.problem is None:
            try:
                self.current = call(*arguments)
                return
            except SignInNeeded:
                self.problem = "sign_in_needed", None
            except GoaError:
                # Only a refusal by the provider proves that there is a connection.
                self.problem = ("provider_error", 401) if len(arguments) > 1 else ("offline", None)
        raise ProviderError(*self.problem)


class Sync:
    """`addresses` has the API address of each provider. `ended` is called after every read of a calendar."""

    def __init__(self, folder, goa, addresses, stop=None, ended=lambda: None):
        self.folder = folder
        self.goa = goa
        self.addresses = addresses
        self.stop = stop or threading.Event()
        self.ended = ended
        self.lock = threading.Lock()
        self.slots = defaultdict(lambda: threading.BoundedSemaphore(AT_ONCE))
        self.calendar_locks = defaultdict(threading.Lock)
        self.reading = set()
        self.failed = {}

    def run(self):
        """Read every active account once. The caller holds the read lock."""
        with self.lock:
            self.failed.clear()
        with Store(self.folder) as store:
            try:
                store.refresh_accounts(self.goa.accounts)
            except (Busy, GoaError) as exc:
                # The accounts known before stay, and each reports its own problem.
                print(f"accounts not refreshed: {type(exc).__name__}", file=sys.stderr)
            accounts = [account for account in store.accounts() if account["state"] == "active"]
        _each(accounts, self._account, len(accounts))

    def claim(self, needed):
        """Choose what to read now for the window, from pairs of calendar and month.

        Return the pairs for load(), and whether any of `needed` is being read.
        """
        now = time.monotonic()
        with self.lock:
            due = [each for each in needed if each not in self.reading
                   and now - self.failed.get(each, -FAILED_SECONDS) >= FAILED_SECONDS]
            self.reading.update(due)
            return due, any(each in self.reading for each in needed)

    def load(self, due):
        """Read the months chosen by claim(). Return whether an account seen as offline answered."""
        try:
            with Store(self.folder) as store:
                accounts = {account["id"]: account for account in store.accounts()}
                calendars = {calendar["id"]: calendar for calendar in store.calendars()}
            months, jobs, answered = defaultdict(list), defaultdict(list), []
            for calendar_id, month in due:
                months[calendar_id].append(month)
            for calendar_id in months.keys() & calendars.keys():
                calendar = calendars[calendar_id]
                # One request range per calendar, so months in between are read as well.
                span = model.months_between(min(months[calendar_id]) + "-01", max(months[calendar_id]) + "-02")
                jobs[calendar["account_id"]].append((calendar, span))

            def work(account):
                results = self._calendars(self._provider(account), jobs[account["id"]])
                problem = next((each for each in WHOLE_ACCOUNT if each in results), None)
                if problem:
                    self._record(account["id"], problem)
                elif account["problem"] == "offline" and None in results:
                    answered.append(account["id"])
            _each([accounts[account_id] for account_id in jobs], work, len(jobs))
            return bool(answered)
        finally:
            with self.lock:
                self.reading.difference_update(due)
            self.ended()

    def _provider(self, account):
        with self.lock:
            slots = self.slots[account["id"]]
        access = Access(self.goa, account["goa_id"])
        return PROVIDERS[account["provider"]](Transport(self.addresses[account["provider"]], access, slots, self.stop))

    def _account(self, account):
        provider = self._provider(account)
        problem = self._attempt("calendars", account["id"], lambda: self._store_read(
            lambda store: store.account_revision(account["id"]), provider.calendars,
            lambda store, listed, revision: store.replace_calendars(account["id"], listed, revision)))
        if problem is None:
            with Store(self.folder) as store:
                calendars = [each for each in store.calendars() if each["account_id"] == account["id"]]
            results = self._calendars(provider, [(calendar, background_months(today())) for calendar in calendars])
            problem = DROPPED if DROPPED in results else next((each for each in PROBLEM_ORDER if each in results), None)
        if problem != DROPPED:
            self._record(account["id"], problem)

    def _record(self, account_id, problem):
        with Store(self.folder) as store:
            store.record_sync(account_id, problem)

    def _calendars(self, provider, jobs):
        """Read the months of several calendars of one account. Return a problem or None for each."""
        results = []
        with self.lock:
            self.reading.update((calendar["id"], month) for calendar, months in jobs for month in months)

        def work(job):
            calendar, months = job
            result = next((each for each in results if each in WHOLE_ACCOUNT), None) \
                or self._attempt("events", calendar["id"], lambda: self._read_calendar(provider, calendar, months))
            results.append(result)
            pairs = [(calendar["id"], month) for month in months]
            with self.lock:
                self.reading.difference_update(pairs)
                if result in PROBLEM_ORDER:
                    self.failed.update(dict.fromkeys(pairs, time.monotonic()))
            self.ended()
        _each(jobs, work, AT_ONCE)
        return results

    def _read_calendar(self, provider, calendar, months):
        first, end = model.month_range(months[0])[0], model.month_range(months[-1])[1]

        def read():
            events = provider.events(calendar["provider_calendar_id"], first, end)
            self._add_create_ids(provider, calendar, events)
            return events
        with self.lock:
            one_at_a_time = self.calendar_locks[calendar["id"]]
        # Each stored read makes the others outdated, so reads of one calendar take turns.
        with one_at_a_time:
            self._store_read(lambda store: store.calendar_revision(calendar["id"]), read,
                             lambda store, events, revision: store.replace_months(calendar["id"], months, events, revision))

    def _add_create_ids(self, provider, calendar, events):
        """Let the store recognize the dates of a new series whose create has no answer yet."""
        missing = {event["series_id"] for event in events if event["series_id"] and not event["create_id"]}
        if not missing:
            return
        with Store(self.folder) as store:
            wanted = store.unconfirmed_series(calendar["id"])
        for series_id in sorted(missing):
            if not wanted:
                return
            create_id = provider.create_id(calendar["provider_calendar_id"], series_id)
            if create_id in wanted:
                wanted.discard(create_id)
                for event in events:
                    if event["series_id"] == series_id:
                        event["create_id"] = create_id

    def _store_read(self, revision_of, read, store_result):
        """Read and store. A result that was overtaken is dropped and read again."""
        for _ in range(READ_TRIES):
            with Store(self.folder) as store:
                revision = revision_of(store)
            result = read()
            with Store(self.folder) as store:
                try:
                    return store_result(store, result, revision)
                except Outdated:
                    pass
        raise ProviderError("incomplete")

    @staticmethod
    def _attempt(what, internal_id, work):
        """Do one part of a pass and return its problem code, DROPPED or None, so that the others go on."""
        try:
            work()
            return None
        except (Outdated, Stopped):
            return DROPPED
        except ProviderError as exc:
            code, status = exc.code, exc.status
        except CertificateError:
            code, status = "no_certificates", None
        except Exception as exc:
            # The text may hold event data, so only the type is logged.
            code, status = "provider_error", type(exc).__name__
        print(f"reading {what} of {internal_id} failed: {code} {status or ''}".rstrip(), file=sys.stderr)
        return code


def _each(items, work, workers):
    """Do `work` for every item in a few threads. They are daemons, so a slow request never keeps the program alive."""
    todo = list(reversed(items))

    def run():
        while True:
            try:
                item = todo.pop()
            except IndexError:
                return
            work(item)
    threads = [threading.Thread(target=run, daemon=True) for _ in range(min(workers, len(items)))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
