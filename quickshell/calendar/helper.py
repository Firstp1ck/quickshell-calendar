"""The window's backend: one JSON request per line on stdin, replies and pushes on stdout.

docs/protocol.md describes every message.
"""
import json
import os
from queue import SimpleQueue
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import config
import deployment
from goa import Goa, GoaError
from hostenv import CertificateError, host_environment
from locks import Busy, ReadLock, SendLock, WindowLock
import model
from store import Refused, Store, StoreError, choices, data_folder, prepare_folder
from sync import ADDRESSES, Sync
from transport import ProviderError
from version import __version__

WORKERS = 4
MAX_LINE = 1_000_000
MAX_RANGE_DAYS = 370
SEND_LOCK_SECONDS = 15
WINDOW_LOCK_SECONDS = 5
# A month older than this is read again when the window shows it.
FRESH_SECONDS = 120
CHECK_SECONDS = 1
WATCH_RETRY_SECONDS = 30
CLOSE_SECONDS = 1
ACCOUNT_PROGRAMS = (["gnome-online-accounts-gtk"], ["gnome-control-center", "online-accounts"])

PROBLEMS = {
    "sign_in_needed": "This account needs a new sign-in.",
    "offline": "No connection.",
    "insecure": "The connection to this server is not secure. It needs https with a valid certificate.",
    "no_access": "The provider refused access.",
    "provider_error": "The provider had a problem.",
    "incomplete": "Not every event could be read.",
    "no_certificates": "No certificate bundle was found. Install the ca-certificates package.",
}


class RequestError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def event_reply(event, zone):
    """One event as the window gets it."""
    entry = event["entry"]
    return {
        "key": event["key"], "calendar": event["calendar_id"], "account": event["account_id"], "color": event["color"],
        "version": event["version"], **_fields(event, zone), "repeat": event["repeat"],
        "series": bool(event["series_id"] or event["repeat"]), "notes_formatted": event["notes_formatted"],
        "guests": event["guests"], "organizer": event["organizer"], "link": event["link"] is not None,
        "view_only": _reason(event["view_only"]), "notes_view_only": _reason(event["notes_view_only"]),
        "edit": entry and _edit_reply(entry, zone),
    }


def _fields(event, zone):
    return {**{name: event[name] for name in model.TEXTS}, **model.local_times(event, zone), "reminders": event["reminders"]}


def _reason(code):
    return code and {"code": code, "message": model.VIEW_ONLY[code]}


def _edit_reply(entry, zone):
    wanted, theirs = entry["wanted"] or {}, entry["theirs"]
    deleting = entry["operation"] == "delete" or entry["then_delete"]
    changed = [name for name in (*model.TEXTS, "repeat", "reminders") if name in wanted] + ["times"] * ("starts" in wanted)
    return {
        "operation_id": entry["operation_id"], "operation": "delete" if deleting else entry["operation"],
        "scope": entry["scope"], "state": "held" if entry["state"] == "waiting" and entry["needs_send"] else entry["state"], "code": entry["code"], "message": entry["message"],
        "changed": changed if entry["operation"] == "update" and not deleting else [],
        "choices": choices(entry), "theirs": theirs and {"version": theirs["version"], "guests": theirs["guests"], **_fields(theirs, zone)},
        "calendar_name": entry["calendar_name"], "account_label": entry["account_label"],
    }


def event_order(event, zone):
    """By first day, all-day events first, then by start; of events that start together, the longest first."""
    first = model.local_times(event, zone)
    parse = model.date.fromisoformat if event["all_day"] else model.instant
    length = parse(event["ends"]) - parse(event["starts"])
    return first["start_date"], not event["all_day"], first["start_time"] or "", -length, event["title"], event["key"]


def same_events(events, join_edited=False):
    """Group the events with the same title and times in different calendars, in the order of `events`.

    The first of a group stands for all: one that can be changed if there is one, otherwise always from the same
    calendar. An event with an open edit stays alone, so that its state is not hidden, except with `join_edited`.
    """
    groups, found = [], {}
    for event in events:
        name = " ".join(event["title"].split()).casefold()
        if event["entry"] and not join_edited or not name:
            groups.append([event])
            continue
        alike = found.setdefault((name, event["all_day"], event["starts"], event["ends"]), [])
        # Two in one calendar are two appointments, or a mistake that the user has to see.
        group = next((each for each in alike if all(other["calendar_id"] != event["calendar_id"] for other in each)), None)
        if group is None:
            group = []
            alike.append(group)
            groups.append(group)
        group.append(event)
    for group in groups:
        group.sort(key=lambda event: (event["view_only"] is not None, event["account_id"], event["calendar_id"]))
    return groups


class Helper:
    """`addresses` has the API address of each provider."""

    def __init__(self, folder, goa, output, addresses):
        self.folder = folder
        self.goa = goa
        self.output = output
        self.output_lock = threading.Lock()
        self.stop = threading.Event()
        self.sync = Sync(folder, goa, addresses, self.stop, lambda: self.notice("events"))
        # What the threads tell the watcher, which alone sends `status` and the results of reading.
        self.wake = threading.Event()
        self.state_lock = threading.Lock()
        self.threads = set()
        self.noticed = set()
        self.greeted = False
        # The series the window loaded, by key. Saving compares it with what the user saw.
        self.series = {}
        self.requests = {
            "hello": self.hello, "accounts": self.accounts, "calendars": self.calendars, "range": self.range,
            "set_calendar_visible": self.set_calendar_visible, "set_account_enabled": self.set_account_enabled,
            "settings": self.settings, "save_settings": self.save_settings, "sync": self.start_sync, "open_link": self.open_link,
            "event": self.event, "open_accounts": self.open_accounts, "install": self.install,
            "save_event": self.save_event, "delete_event": self.delete_event, "load_series": self.load_series,
            "resolve_conflict": self.resolve_conflict, "discard_edit": self.discard_edit, "send_edits": self.send_edits,
        }

    def emit(self, message):
        line = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace") + b"\n"
        with self.output_lock:
            if self.stop.is_set() and "event" in message:
                return
            try:
                self.output.write(line)
                self.output.flush()
            except BrokenPipeError:
                # The window is gone; the closed stdin ends the loop.
                os.dup2(os.open(os.devnull, os.O_WRONLY), self.output.fileno())

    def changed(self, *what):
        self.emit({"event": "changed", "what": list(what)})

    def answer(self, line):
        """Answer one line. Whatever it holds, exactly one reply leaves."""
        request_id = name = None
        try:
            try:
                request = json.loads(line)
            except (ValueError, RecursionError):
                raise RequestError("bad_request", "The request is not valid JSON.") from None
            if not isinstance(request, dict) or type(request.get("id")) is not int:
                raise RequestError("bad_request", "A request needs a whole number as id.")
            request_id = request["id"]
            name = request.get("request")
            if not isinstance(name, str) or name not in self.requests:
                raise RequestError("unknown_request", "This request is not known.")
            reply = {"ok": True, **self.requests[name](request)}
        except model.Invalid as exc:
            reply = {"ok": False, "code": "invalid", "message": str(exc), "field": exc.field}
        except (RequestError, Refused) as exc:
            reply = {"ok": False, "code": exc.code, "message": str(exc)}
        except config.ConfigChanged as exc:
            reply = {"ok": False, "code": "settings_changed", "message": str(exc)}
        except config.ConfigError as exc:
            reply = {"ok": False, "code": "bad_request", "message": str(exc)}
        except Busy:
            reply = {"ok": False, "code": "busy", "message": "The calendar is busy. Try again in a moment."}
        except StoreError as exc:
            reply = {"ok": False, "code": "database", "message": str(exc)}
        except Exception as exc:
            # The text of an unexpected error may hold event data, so only its type is reported.
            print(f"request failed: {type(exc).__name__}", file=sys.stderr)
            reply = {"ok": False, "code": "internal", "message": "Something went wrong in the calendar helper."}
        self.emit({"reply": request_id, **reply})
        if name == "hello":
            self.greeted = True
            self.wake.set()

    @staticmethod
    def _value(request, name, kind):
        value = request.get(name)
        if type(value) is not kind:
            raise RequestError("bad_request", f"The request needs {name}.")
        return value

    def hello(self, _request):
        return {"version": __version__, "zone": model.local_zone(), **self.settings(_request)}

    def settings(self, _request):
        settings, revision, problem = config.load()
        return {"settings": settings.as_dict(), "revision": revision, "problem": problem,
                "installed": deployment.unit_path(deployment.TIMER).exists()}

    def install(self, request):
        """Install the running program for this user, as `--install` does."""
        try:
            problems = deployment.install_app()
        except (deployment.DeploymentError, OSError) as exc:
            raise RequestError("install_failed", f"The calendar was not installed. {exc}") from None
        problem = {"code": "background_off", "message": " ".join(problems)} if problems else None
        return {**self.settings(request), "problem": problem}

    def save_settings(self, request):
        settings = config.from_dict(self._value(request, "settings", dict))
        before = config.load()[0]
        revision = config.save(settings, self._value(request, "revision", str))
        self.changed("settings", "calendars")
        installed, problem = deployment.unit_path(deployment.TIMER).exists(), None
        if installed and settings.background_sync != before.background_sync:
            try:
                deployment.switch_timer(settings.background_sync)
            except deployment.DeploymentError as exc:
                problem = {"code": "timer_failed", "message": f"The setting was saved, but the sync timer did not follow. {exc}"}
        return {"settings": settings.as_dict(), "revision": revision, "problem": problem, "installed": installed}

    def accounts(self, _request):
        """List accounts. An unreachable GOA is reported and changes nothing."""
        problem = None
        zone = model.local_zone()
        with Store(self.folder) as store:
            try:
                if store.refresh_accounts(self.goa.accounts):
                    self.changed("accounts", "calendars", "events")
            except GoaError as exc:
                problem = {"code": exc.code, "message": str(exc)}
            edits = [event_reply(event, zone) for event in store.edits()]
            accounts = [{
                "account": row["id"], "provider": row["provider"], "label": row["label"], "color": row["color"],
                "state": row["state"], "attention": bool(row["attention"]),
                "synced_at": row["synced_at"] and model.local_minute(row["synced_at"], zone),
                "problem": row["problem"] and {"code": row["problem"], "message": PROBLEMS[row["problem"]]},
                "edits": [edit for edit in edits if edit["account"] == row["id"]],
            } for row in store.accounts()]
        return {"goa_problem": problem, "accounts": accounts}

    def calendars(self, _request):
        with Store(self.folder) as store:
            rows = store.calendars()
        usable = [row for row in rows if row["writable"] and row["state"] == "active"]
        chosen = config.load()[0].default_calendar
        default = next((row["id"] for row in usable if row["id"] == chosen), None) \
            or next((row["id"] for row in usable if row["main"]), None) or (usable[0]["id"] if usable else None)
        return {"default_calendar": default, "calendars": [{
            "calendar": row["id"], "account": row["account_id"], "name": row["name"], "color": row["color"],
            "writable": bool(row["writable"]), "visible": bool(row["visible"]),
        } for row in rows]}

    def range(self, request):
        generation = self._value(request, "generation", int)
        first, end = (self._value(request, name, str) for name in ("start", "end"))
        days = (model.read_day(end, "end") - model.read_day(first, "start")).days
        if not 0 < days <= MAX_RANGE_DAYS:
            raise RequestError("bad_request", f"A range needs 1 to {MAX_RANGE_DAYS} days.")
        zone = model.local_zone()
        with Store(self.folder) as store:
            old = model.utc_text(model.instant(model.now()) - model.timedelta(seconds=FRESH_SECONDS))
            events, coverage = store.range(first, end, zone, old)
        due, loading = self.sync.claim(coverage["unread"])
        if due:
            self.background(self._load, due)
        read_at = coverage["read_at"]
        events.sort(key=lambda event: event_order(event, zone))
        return {"generation": generation, "start": first, "end": end,
                "coverage": {"complete": coverage["complete"], "loading": loading,
                             "read_at": read_at and model.local_minute(read_at, zone)},
                "events": [event_reply(event, zone) for event in events],
                "same": [[event["key"] for event in group] for group in same_events(events) if len(group) > 1]}

    def set_calendar_visible(self, request):
        with Store(self.folder) as store:
            store.set_calendar_visible(self._value(request, "calendar", str), self._value(request, "visible", bool))
        self.changed("calendars", "events")
        return {}

    def set_account_enabled(self, request):
        account_id, enabled = self._value(request, "account", str), self._value(request, "enabled", bool)
        with Store(self.folder) as store, SendLock(self.folder, SEND_LOCK_SECONDS) as lock:
            store.set_account_enabled(account_id, enabled, lock)
        self.changed("accounts", "calendars", "events")
        return {}

    def start_sync(self, _request=None):
        lock = ReadLock(prepare_folder(self.folder))
        try:
            lock.__enter__()
        except Busy:
            return {"started": False}
        self.background(self._sync, lock)
        return {"started": True}

    def open_link(self, request):
        with Store(self.folder) as store:
            event = store.find(self._value(request, "key", str))
        if event is None:
            raise RequestError("not_found", "This event no longer exists.")
        if event["link"] is None:
            raise RequestError("bad_link", "This event has no link that can be opened.")
        try:
            browser = subprocess.Popen(["xdg-open", event["link"]], env=host_environment(), start_new_session=True,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise RequestError("missing_program", "xdg-open is missing. Install the xdg-utils package.") from None
        # Without a wait, the ended program would stay as a zombie.
        threading.Thread(target=browser.wait, daemon=True).start()
        return {}

    def event(self, request):
        with Store(self.folder) as store:
            event = store.current(self._value(request, "key", str))
            if event is None:
                store.check_available(self._value(request, "calendar", str))
                raise RequestError("not_found", "This event no longer exists.")
        return {"event": event_reply(event, model.local_zone())}

    def open_accounts(self, _request):
        for command in ACCOUNT_PROGRAMS:
            try:
                window = subprocess.Popen(command, env=host_environment(), start_new_session=True,
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except FileNotFoundError:
                continue
            threading.Thread(target=window.wait, daemon=True).start()
            return {}
        raise RequestError("missing_program", "Install gnome-online-accounts-gtk or gnome-control-center to add accounts.")

    # Edits

    def save_event(self, request):
        operation_id, scope = self._operation(request, "operation_id"), self._scope(request)
        fields, zone = self._value(request, "fields", dict), model.local_zone()
        with Store(self.folder) as store:
            if request.get("key") is None:
                if scope != "event":
                    raise RequestError("bad_request", "A new event has the scope event.")
                key = store.queue_create(operation_id, self._value(request, "calendar", str), model.read_fields(fields, zone))
            else:
                key, seen = self._value(request, "key", str), self._value(request, "seen", dict)
                key = store.accepted(operation_id) or store.queue_update(
                    operation_id, key, seen, fields, zone, scope, self._loaded(store, key, seen, scope))
        return self._queued(key)

    def delete_event(self, request):
        operation_id, scope = self._operation(request, "operation_id"), self._scope(request)
        key, seen = self._value(request, "key", str), self._value(request, "seen", dict)
        with Store(self.folder) as store:
            key = store.accepted(operation_id) or store.queue_delete(
                operation_id, key, seen, model.local_zone(), scope, self._loaded(store, key, seen, scope))
        return self._queued(key)

    def _queued(self, key):
        self.changed("accounts", "events")
        self.background(self._send)
        return {"key": key}

    def load_series(self, request):
        with Store(self.folder) as store:
            key = self._value(request, "key", str)
            event = store.find(store.date_of_series(key) or key)
            if event is None:
                raise RequestError("not_found", "This event no longer exists.")
            if not event["series_id"]:
                raise RequestError("bad_request", "This event does not repeat.")
            account = next(each for each in store.accounts() if each["id"] == event["account_id"])
            if account["state"] != "active":
                raise RequestError("account_inactive", "This account is switched off.")
            series = store.series_event(event, self._read_series(account, event["provider_calendar_id"], event["series_id"]))
        if event["view_only"] == "read_only_calendar":
            series["view_only"] = event["view_only"]
        self.series[series["key"]] = series
        return {"series": {**event_reply(series, model.local_zone()), "series": True}}

    def _read_series(self, account, calendar_id, series_id):
        try:
            series = self.sync.read_series(account, calendar_id, series_id)
        except CertificateError:
            raise RequestError("offline", PROBLEMS["no_certificates"]) from None
        except ProviderError as exc:
            if exc.status not in (404, 410):
                raise RequestError("offline", PROBLEMS[exc.code]) from None
            series = None
        if series is None:
            raise RequestError("not_found", "This series no longer exists.")
        if not series["all_day"] and not model.is_zone(series["zone"]):
            raise RequestError("series_view_only", "This series uses a time zone of its own and can only be changed in the browser.")
        return series

    def _loaded(self, store, key, seen, scope):
        """The series the user opened, or None for one date or when there already is an open edit.

        After a restart of the helper the series is known only as `seen`, so it is read again.
        """
        if scope == "event" or store.has_edit(key):
            return None
        if key not in self.series:
            date = store.date_of_series(key)
            if date is None:
                store.check_available(self._value(seen, "calendar", str))
                raise RequestError("changed_again", "The series is not known any more. Open it again.")
            self.load_series({"key": date})
        return self.series[key]

    def resolve_conflict(self, request):
        operation_id, choice = self._operation(request, "operation_id"), self._value(request, "choice", str)
        shown = None if request.get("shown_version") is None else self._value(request, "shown_version", str)
        new_id = None if request.get("new_operation_id") is None else self._operation(request, "new_operation_id")
        with Store(self.folder) as store:
            store.resolve(operation_id, choice, shown, new_id)
        self._queued(None)
        return {}

    def discard_edit(self, request):
        operation_id = self._operation(request, "operation_id")
        with Store(self.folder) as store, SendLock(self.folder, SEND_LOCK_SECONDS) as lock:
            store.discard(operation_id, lock)
        self.changed("accounts", "events")
        return {}

    def send_edits(self, request):
        operation_ids = self._value(request, "operation_ids", list)
        if not all(isinstance(each, str) for each in operation_ids):
            raise RequestError("bad_request", "The request needs a list of edits.")
        with Store(self.folder) as store:
            store.allow_send(operation_ids)
        self._queued(None)
        return {}

    def _operation(self, request, name):
        value = self._value(request, name, str)
        if not re.fullmatch("[0-9a-f]{32}", value):
            raise RequestError("bad_request", f"{name} has to be a UUID without dashes.")
        return value

    def _scope(self, request):
        scope = self._value(request, "scope", str)
        if scope not in ("event", "series"):
            raise RequestError("bad_request", "The scope is event or series.")
        return scope

    # Background work

    def background(self, work, *arguments):
        """Run a pass beside the requests. The thread is a daemon, so a slow answer never delays the end."""
        def run():
            try:
                work(*arguments)
            except Exception as exc:
                print(f"background work failed: {type(exc).__name__}", file=sys.stderr)
            finally:
                with self.state_lock:
                    self.threads.discard(thread)
                self.wake.set()
        thread = threading.Thread(target=run, daemon=True)
        with self.state_lock:
            self.threads.add(thread)
        thread.start()
        self.wake.set()

    def _sync(self, lock):
        try:
            self.sync.run()
        finally:
            lock.__exit__()

    def _load(self, due):
        if self.sync.load(due):
            # The connection is back, so the other months and accounts can be read too.
            self.start_sync()

    def _send(self):
        if self.sync.send():
            self.start_sync()

    def notice(self, what):
        """Let the watcher push `changed`, even when the database stayed the same."""
        with self.state_lock:
            self.noticed.add(what)
        self.wake.set()

    def watch(self):
        """Push `changed` and `status` until close(), also for changes made by other processes."""
        marks = status = None
        while not self.stop.is_set():
            try:
                with Store(self.folder) as store:
                    version = None
                    while not self.stop.is_set():
                        with self.state_lock:
                            noticed, self.noticed = self.noticed, set()
                        latest = store.data_version()
                        if latest != version:
                            # The version also moves when a commit changed nothing that the window shows.
                            version, before, marks = latest, marks or {}, store.marks()
                            noticed |= {what for what in before if before[what] != marks[what]}
                        if noticed:
                            self.changed(*sorted(noticed))
                        current = self.status(store)
                        if self.greeted and current != status:
                            status = current
                            self.emit(status)
                        self.wake.wait(CHECK_SECONDS)
                        self.wake.clear()
            except (StoreError, OSError, sqlite3.Error) as exc:
                print(f"watching the database failed: {type(exc).__name__}", file=sys.stderr)
                self.notice("events")
                self.stop.wait(WATCH_RETRY_SECONDS)

    def status(self, store):
        active = [row for row in store.accounts() if row["state"] == "active"]
        synced = [row["synced_at"] for row in active if row["synced_at"] and not row["attention"]]
        with self.state_lock:
            syncing = bool(self.threads)
        return {"event": "status", "syncing": syncing,
                # One answer proves that there is a connection. Null says nothing about it.
                "offline": {row["online"] for row in active} - {None} == {0},
                "synced_at": model.local_minute(min(synced), model.local_zone()) if synced else None,
                **store.edit_counts(), "sign_in": [row["id"] for row in active if row["attention"]]}

    def close(self, workers=()):
        """End the background work and the `workers`. What is still waiting for an answer is left behind."""
        # Without the output lock, which a thread holds for as long as the window does not read.
        self.stop.set()
        self.wake.set()
        deadline = time.monotonic() + CLOSE_SECONDS
        try:
            for thread in workers:
                thread.join(max(0, deadline - time.monotonic()))
            with self.state_lock:
                threads = list(self.threads)
            for thread in threads:
                thread.join(max(0, deadline - time.monotonic()))
        finally:
            self.goa.close()


def serve(helper, stream):
    """Answer requests until the stream ends or the process is told to end, and then end the process."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    lines = SimpleQueue()

    def work():
        while (line := lines.get()) is not None:
            helper.answer(line)
    # Daemons, unlike the threads of an executor, so that a slow answer never delays the end.
    workers = [threading.Thread(target=work, daemon=True) for _ in range(WORKERS)]
    for thread in (*workers, threading.Thread(target=helper.watch, daemon=True)):
        thread.start()
    try:
        while line := stream.readline(MAX_LINE):
            if not line.endswith(b"\n") and len(line) == MAX_LINE:
                while (rest := stream.readline(MAX_LINE)) and not rest.endswith(b"\n"):
                    pass
                line = b""
            lines.put(line)
    except SystemExit:
        pass
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    for _ in workers:
        lines.put(None)
    helper.close(workers)
    # A normal end would wait for the output buffer, which a blocked thread may hold. Every reply was flushed.
    os._exit(0)


def main():
    folder = prepare_folder(data_folder())
    with WindowLock(folder, WINDOW_LOCK_SECONDS, shared=True):
        serve(Helper(folder, Goa(), sys.stdout.buffer, ADDRESSES), sys.stdin.buffer)


if __name__ == "__main__":
    main()
