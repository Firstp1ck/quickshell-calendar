"""One pass over the accounts: send the waiting edits, then read calendars and events into the store.

Only send() can write to a provider, and only what is in the outbox.
"""
from collections import defaultdict
from datetime import datetime
import sys
import threading
import time
import caldav
import google
from goa import PASSWORD_PROVIDERS, GoaError, SignInNeeded
from hostenv import CertificateError
from locks import Busy, SendLock
import microsoft
import model
from send import ACCOUNT_PROBLEMS, Replaced, Sender
from store import Outdated, Store
from transport import AT_ONCE, ProviderError, Stopped, Transport

ADDRESSES = {"google": google.ADDRESS, "ms_graph": microsoft.ADDRESS}
PROVIDERS = {"google": google.Google, "ms_graph": microsoft.Microsoft}
MONTHS_BACK, MONTHS_AHEAD = 1, 6
# How often a result is read again because an edit or another read came in between.
READ_TRIES = 3
# After a failure, viewing the same month again does not ask the provider again for this long.
FAILED_SECONDS = 120
# Another process can hold the send lock for as long as one edit takes.
SEND_LOCK_SECONDS = 60
# An account shows its worst problem. The first three stop every calendar of the account.
PROBLEM_ORDER = ("sign_in_needed", "offline", "insecure", "no_certificates", "no_access", "provider_error", "incomplete")
WHOLE_ACCOUNT = PROBLEM_ORDER[:3]
# Nothing to report: the account was switched off, the program is ending, or the account's GOA ID has another owner.
DROPPED, REPLACED = "dropped", "replaced"


def today():
    return datetime.now(model.zone_info(model.local_zone())).date()


def background_months(day):
    current = day.year * 12 + day.month - 1
    return [f"{month // 12:04}-{month % 12 + 1:02}" for month in range(current - MONTHS_BACK, current + MONTHS_AHEAD + 1)]


class Access:
    """One token or login for one account and pass, kept in memory only. After a failure GOA is not asked again."""

    def __init__(self, goa, account):
        self.goa = goa
        self.account = account
        self.lock = threading.Lock()
        self.current = self.problem = None

    def token(self):
        with self.lock:
            if self.current is None:
                self._ask(self.goa.login if self.account["provider"] in PASSWORD_PROVIDERS else self.goa.token)
            return self.current

    def renew(self, refused):
        """Replace a token after a 401, once for all requests that used it."""
        with self.lock:
            if self.current == refused:
                self.current = None
                self._ask(self.goa.token_after_refusal, refused)

    def refused_again(self, refused):
        """The provider refused a new token too, so no request of this pass can succeed."""
        with self.lock:
            if self.current == refused:
                self.current = None
                self.problem = ProviderError, "sign_in_needed", 401

    def _ask(self, call, *refused):
        if self.problem is None:
            goa_id = self.account["goa_id"]
            try:
                token = call(goa_id, *refused)
                if model.key(goa_id, *self.goa.owner(goa_id)) == self.account["id"]:
                    self.current = token
                    return
                self.problem = (Replaced,)
            except SignInNeeded:
                self.problem = ProviderError, "sign_in_needed"
            except GoaError:
                # Only a refusal by the provider proves that there is a connection.
                self.problem = (ProviderError, "provider_error", 401) if refused else (ProviderError, "offline")
        kind, *details = self.problem
        raise kind(*details)


class Sync:
    """`addresses` has the API address of each provider that has one for all accounts. `ended` is called after every read of a calendar."""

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
        """Send what is waiting, and then read every active account once. The caller holds the read lock."""
        with self.lock:
            self.failed.clear()
        with Store(self.folder) as store:
            try:
                store.refresh_accounts(self.goa.accounts)
            except (Busy, GoaError) as exc:
                # The accounts known before stay, and each reports its own problem.
                print(f"accounts not refreshed: {type(exc).__name__}", file=sys.stderr)
        self._send_all()
        accounts = self._active()
        _each(accounts, self._account, len(accounts))

    def _active(self):
        with Store(self.folder) as store:
            return [account for account in store.accounts() if account["state"] == "active"]

    def send(self):
        """Send the waiting edits, and read the months again that they made outdated, like those of a series.

        Return whether an account seen as offline answered.
        """
        back = self._send_all()
        with Store(self.folder) as store:
            due, _ = self.claim(store.stale(background_months(today())))
        return self.load(due) or back if due else back

    def _send_all(self):
        with Store(self.folder) as store:
            if not store.edit_counts()["waiting"]:
                return False
        return any([self._send_account(account) for account in self._active()])

    def _send_account(self, account):
        """Send the edits of one account, oldest first. Return whether it was offline before and answered."""
        provider, problem, left = self._provider(account), None, set()
        try:
            while problem not in ACCOUNT_PROBLEMS and not self.stop.is_set():
                # Held for one edit at a time, so that nobody waits for all of them.
                with Store(self.folder) as store, SendLock(self.folder, SEND_LOCK_SECONDS) as lock:
                    store.recover(lock)
                    # An edit made while its event was being sent follows under the same ID.
                    operation_id = next((each for each in store.sendable(account["id"]) if each not in left), None)
                    if operation_id is None:
                        break
                    problem = Sender(store, lock, provider).send(operation_id)
                    if problem:
                        left.add(operation_id)
        except (Busy, Replaced, Stopped) as exc:
            print(f"sending for {account['id']} stopped: {type(exc).__name__}", file=sys.stderr)
            return False
        if problem in ACCOUNT_PROBLEMS:
            self._record(account["id"], problem, provider)
        return account["problem"] == "offline" and provider.transport.answered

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
                provider = self._provider(account)
                results = self._calendars(provider, jobs[account["id"]])
                problem = next((each for each in WHOLE_ACCOUNT if each in results), None)
                if problem:
                    self._record(account["id"], problem, provider)
                elif account["problem"] == "offline" and provider.transport.answered:
                    answered.append(account["id"])
            _each([accounts[account_id] for account_id in jobs], work, len(jobs))
            return bool(answered)
        finally:
            with self.lock:
                self.reading.difference_update(due)
            self.ended()

    def read_series(self, account, calendar_id, series_id):
        """The series itself, or None when it was cancelled."""
        provider = self._provider(account)
        try:
            series = provider.series(calendar_id, series_id)
            if series and series["reminders"] is None:
                try:
                    series["reminders"] = provider.default_reminders(calendar_id)
                except ProviderError as error:
                    # Without the status, which would say that the series is gone.
                    raise ProviderError(error.code) from None
            return series
        except (Replaced, Stopped):
            raise ProviderError("offline") from None

    def _provider(self, account):
        with self.lock:
            slots = self.slots[account["id"]]
        access = Access(self.goa, account)
        if account["provider"] in PASSWORD_PROVIDERS:
            return caldav.CalDav(caldav.Transport(access, slots, self.stop))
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
            problem = next((each for each in (DROPPED, REPLACED, *PROBLEM_ORDER) if each in results), None)
        if problem not in (DROPPED, REPLACED):
            self._record(account["id"], problem, provider)

    def _record(self, account_id, problem, provider):
        with Store(self.folder) as store:
            store.record_sync(account_id, problem, provider.transport.answered)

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
                if result not in (None, DROPPED):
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

    def _attempt(self, what, internal_id, work):
        """Do one part of a pass and return its problem code, DROPPED, REPLACED or None, so that the others go on."""
        try:
            work()
            return None
        except (Outdated, Stopped):
            return DROPPED
        except Replaced:
            return REPLACED
        except ProviderError as exc:
            code, status = exc.code, exc.status
        except CertificateError:
            code, status = "no_certificates", None
        except Exception as exc:
            # The text may hold event data, so only the type is logged.
            code, status = "provider_error", type(exc).__name__
        if self.stop.is_set():
            # The end itself makes GOA calls fail.
            return DROPPED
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
