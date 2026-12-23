"""One local HTTP server for Google Calendar v3 and Microsoft Graph v1.0.

It behaves as measured in section 10 of the v0.1.0 plan. Events are kept in the provider's own JSON.
Google paths start with /calendar/v3 and Microsoft paths with /v1.0, like the real services.

    with FakeProvider() as fake:
        fake.add_calendar("google", "home", "Home")
        fake.add_event("google", "home", {...})
        fake.fault(status=503, path="/events")
"""
import copy
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
import uuid
from zoneinfo import ZoneInfo

UTC = timezone.utc
MAX_DATES = 1000
GOOGLE_REASONS = {400: "invalid", 401: "authError", 403: "forbidden", 404: "notFound", 409: "duplicate",
                  410: "deleted", 412: "conditionNotMet", 429: "rateLimitExceeded"}
GRAPH_CODES = {400: "ErrorInvalidRequest", 401: "InvalidAuthenticationToken", 403: "ErrorAccessDenied",
               404: "ErrorItemNotFound", 412: "ErrorIrresolvableConflict", 429: "ApplicationThrottled"}


# Outlook keeps Windows zone names. These two are enough for the tests.
WINDOWS = {"W. Europe Standard Time": "Europe/Berlin", "Eastern Standard Time": "America/New_York"}


def zone_rules(name):
    return ZoneInfo(WINDOWS.get(name, name))


class Failure(Exception):
    def __init__(self, status, reason=None, headers=None):
        super().__init__(status)
        self.status, self.reason, self.headers = status, reason, headers or {}


class Item:
    """A stored event. A series also holds its changed and deleted dates by original start."""

    def __init__(self, item_id, data):
        self.id, self.data = item_id, data
        self.version, self.deleted, self.dates = 1, False, {}


def merge(old, new):
    """Apply a PATCH body: objects merge and null removes a field."""
    result = dict(old)
    for name, value in new.items():
        if value is None:
            result.pop(name, None)
        elif isinstance(value, dict) and isinstance(result.get(name), dict):
            result[name] = merge(result[name], value)
        else:
            result[name] = value
    return result


def without_nulls(body):
    """A new event has no field that was sent as null."""
    return {name: without_nulls(value) if isinstance(value, dict) else value for name, value in body.items() if value is not None}


def parse(value):
    """Read a provider's start or end as an aware moment. Dates count as midnight UTC."""
    if value.get("date"):
        return datetime.fromisoformat(value["date"]).replace(tzinfo=UTC)
    moment = datetime.fromisoformat(value["dateTime"])
    return moment if moment.tzinfo else moment.replace(tzinfo=zone_rules(value["timeZone"]))


def moved(value, days):
    """The same wall time some days later."""
    if value.get("date"):
        return {**value, "date": (date.fromisoformat(value["date"]) + timedelta(days)).isoformat()}
    zone = zone_rules(value["timeZone"])
    wall = datetime.fromisoformat(value["dateTime"])
    if wall.tzinfo:
        wall = wall.astimezone(zone).replace(tzinfo=None)
        return {**value, "dateTime": (wall + timedelta(days)).replace(tzinfo=zone).isoformat()}
    return {**value, "dateTime": (wall + timedelta(days)).isoformat()}


def next_date(first, every, step):
    if every in ("daily", "weekly"):
        return first + timedelta(step * (7 if every == "weekly" else 1))
    months = first.year * 12 + first.month - 1 + step * (12 if every == "yearly" else 1)
    try:
        return first.replace(year=months // 12, month=months % 12 + 1)
    except ValueError:
        # A month without this day has no date, as with both providers' rules for fixed days.
        return None


class Provider:
    """What both services share: calendars, version checks, and the dates of a series."""

    def __init__(self, fake):
        self.fake = fake
        self.calendars = {}

    def add(self, calendar_id, data):
        item = Item(data.get("id") or uuid.uuid4().hex, copy.deepcopy(data))
        item.data.pop("id", None)
        self.check(item.data)
        self.calendars[calendar_id]["events"][item.id] = item
        return item

    def calendar(self, calendar_id):
        if calendar_id not in self.calendars:
            raise Failure(404)
        return self.calendars[calendar_id]

    def dates(self, item):
        """Yield (original start, start day offset) for a series."""
        every, until = self.rule(item.data)
        first = parse(item.data["start"])
        zone = zone_rules(item.data["start"].get("timeZone") or "UTC")
        first_day = first.astimezone(zone).date() if not item.data["start"].get("date") else first.date()
        for step in range(MAX_DATES):
            day = next_date(first_day, every, step)
            if day is None:
                continue
            offset = (day - first_day).days
            start = parse(moved(item.data["start"], offset))
            if until and (day > until if not isinstance(until, datetime) else start > until):
                return
            yield start, offset

    def occurrence(self, item, start, offset):
        """The event on one date of a series, or None when that date was deleted."""
        change = item.dates.get(start)
        if change is None:
            return {**item.data, "start": moved(item.data["start"], offset), "end": moved(item.data["end"], offset)}
        return change["data"]

    def find(self, calendar_id, event_id):
        """Return (item, original start) and the start's day offset for one date of a series."""
        events = self.calendar(calendar_id)["events"]
        if event_id in events:
            return events[event_id], None, 0
        for item in events.values():
            if self.is_series(item.data):
                for start, offset in self.dates(item):
                    if self.occurrence_id(item, start) == event_id:
                        return item, start, offset
        raise Failure(404)

    def in_range(self, calendar_id, first, end):
        found = []
        for item in self.calendar(calendar_id)["events"].values():
            if item.deleted:
                continue
            if not self.is_series(item.data):
                found.append((item, None, item.data))
                continue
            for start, offset in self.dates(item):
                data = self.occurrence(item, start, offset)
                if data is not None:
                    found.append((item, start, data))
        hits = [each for each in found if parse(each[2]["start"]) < end and parse(each[2]["end"]) > first]
        return sorted(hits, key=lambda each: parse(each[2]["start"]))

    def page(self, items, size, query):
        position = int(query.get("page", "0"))
        size = min(size, self.fake.page_size or size)
        following = position + size if position + size < len(items) else None
        return items[position:position + size], following

    def write_date(self, item, start, offset, body):
        change = item.dates.get(start)
        if change and change["data"] is None:
            raise Failure(404)
        data = merge(self.occurrence(item, start, offset), body)
        data.pop("recurrence", None)
        self.check(data)
        item.dates[start] = {"data": data, "version": (change["version"] if change else 1) + 1}

    def write_series(self, item, body):
        data = merge(item.data, body)
        self.check(data)
        times_changed = any(data.get(name) != item.data.get(name) for name in ("start", "end"))
        title_changed = data.get(self.TITLE) != item.data.get(self.TITLE)
        item.data = data
        if times_changed:
            item.dates.clear()
        elif title_changed and self.TITLE_OVERWRITES_DATES:
            for change in item.dates.values():
                if change["data"] is not None:
                    change["data"][self.TITLE] = data.get(self.TITLE)


class Google(Provider):
    TITLE = "summary"
    TITLE_OVERWRITES_DATES = True

    def check(self, data):
        for name in ("start", "end"):
            value = data.get(name)
            if not isinstance(value, dict) or bool(value.get("date")) == bool(value.get("dateTime")):
                raise Failure(400)
        if parse(data["end"]) < parse(data["start"]):
            raise Failure(400)
        reminders = data.get("reminders") or {}
        overrides = reminders.get("overrides") or []
        if len(overrides) > 5 or overrides and reminders.get("useDefault"):
            raise Failure(400)

    def is_series(self, data):
        return bool(data.get("recurrence"))

    def rule(self, data):
        parts = dict(part.split("=") for part in data["recurrence"][0].removeprefix("RRULE:").split(";"))
        until = parts.get("UNTIL")
        if until:
            timed = "T" in until
            if timed == bool(data["start"].get("date")):
                raise Failure(400)
            until = datetime.strptime(until, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC) if timed \
                else datetime.strptime(until, "%Y%m%d").date()
        return parts["FREQ"].lower(), until

    def occurrence_id(self, item, start):
        return f"{item.id}_{start.astimezone(UTC):%Y%m%d}" + ("" if item.data["start"].get("date")
                                                              else f"T{start.astimezone(UTC):%H%M%S}Z")

    def show(self, item, start=None, data=None):
        data = data if data is not None else item.data
        shown = {"kind": "calendar#event", "status": "cancelled" if item.deleted else "confirmed",
                 "eventType": "default", "organizer": {"email": "me@example.com", "self": True},
                 "reminders": {"useDefault": True}, "creator": {"email": "me@example.com", "self": True},
                 "htmlLink": f"https://calendar.example.com/event?eid={item.id}", **copy.deepcopy(data),
                 # A date of a series carries the version of the series.
                 "id": item.id, "etag": f'"{item.version}"'}
        if start is not None:
            shown.pop("recurrence", None)
            original = {"date": start.date().isoformat()} if item.data["start"].get("date") \
                else {"dateTime": start.isoformat(), "timeZone": item.data["start"].get("timeZone")}
            shown.update(id=self.occurrence_id(item, start), recurringEventId=item.id, originalStartTime=original)
        return shown

    def handle(self, method, path, query, body, headers):
        if path == ["users", "me", "calendarList"] and method == "GET":
            entries = [{"id": key, "summary": each["name"], "accessRole": "owner" if each["writable"] else "reader",
                        **({"primary": True} if each["main"] else {})} for key, each in self.calendars.items()]
            entries, following = self.page(entries, int(query.get("maxResults", 100)), {"page": query.get("pageToken", "0")})
            return 200, {"kind": "calendar#calendarList", "items": entries,
                         **({"nextPageToken": str(following)} if following else {})}
        if path[:3] == ["users", "me", "calendarList"] and len(path) == 4 and method == "GET":
            calendar = self.calendar(path[3])
            return 200, {"kind": "calendar#calendarListEntry", "id": path[3], "summary": calendar["name"],
                         "defaultReminders": calendar["default_reminders"]}
        if path[0] != "calendars" or len(path) not in (2, 3, 4) or (len(path) > 2 and path[2] != "events"):
            raise Failure(404)
        calendar = self.calendar(path[1])
        if len(path) == 2 and method == "GET":
            return 200, {"kind": "calendar#calendar", "id": path[1], "summary": calendar["name"]}
        if len(path) == 3 and method == "GET":
            return 200, self.list(path[1], query)
        if method != "GET" and not calendar["writable"]:
            raise Failure(403)
        if len(path) == 3 and method == "POST":
            if body.get("id") in calendar["events"]:
                raise Failure(409)
            if body.get("id") and not re.fullmatch(r"[a-v0-9]{5,1024}", body["id"]):
                raise Failure(400)
            return 200, self.show(self.add(path[1], without_nulls(body)))
        if len(path) == 4:
            return self.one(method, path[1], path[3], body, headers)
        raise Failure(404)

    def list(self, calendar_id, query):
        if query.get("singleEvents") != "true":
            raise Failure(400)
        found = self.in_range(calendar_id, *(datetime.fromisoformat(query[name]) for name in ("timeMin", "timeMax")))
        events = [self.show(*each) for each in found]
        events, following = self.page(events, int(query.get("maxResults", 250)), {"page": query.get("pageToken", "0")})
        return {"kind": "calendar#events", "items": events,
                "defaultReminders": self.calendar(calendar_id)["default_reminders"], **({"nextPageToken": str(following)} if following else {})}

    def one(self, method, calendar_id, event_id, body, headers):
        item, start, offset = self.find(calendar_id, event_id)
        data = self.occurrence(item, start, offset) if start else item.data
        shown = lambda: self.show(item, start, self.occurrence(item, start, offset) if start else item.data)
        if method == "GET":
            if data is None:
                return 200, {**self.show(item, start, {}), "status": "cancelled"}
            return 200, shown()
        if method == "DELETE" and (item.deleted or data is None):
            raise Failure(410)
        if headers.get("If-Match") not in (None, "*", f'"{item.version}"'):
            raise Failure(412)
        if method == "DELETE":
            if start:
                item.dates[start] = {"data": None, "version": 1}
            else:
                item.deleted = True
            item.version += 1
            return 204, None
        if method != "PATCH" or item.deleted or data is None:
            raise Failure(404)
        if start:
            self.write_date(item, start, offset, body)
        else:
            self.write_series(item, body)
        item.version += 1
        return 200, shown()


class Microsoft(Provider):
    TITLE = "subject"
    TITLE_OVERWRITES_DATES = False

    def check(self, data):
        for name in ("start", "end"):
            value = data.get(name)
            if not isinstance(value, dict) or not value.get("dateTime") or not value.get("timeZone"):
                raise Failure(400)
        start, end = parse(data["start"]), parse(data["end"])
        if end < start:
            raise Failure(400)
        if data.get("isAllDay") and any(datetime.fromisoformat(data[name]["dateTime"]).time() != datetime.min.time()
                                        for name in ("start", "end")):
            raise Failure(400)

    def is_series(self, data):
        return bool(data.get("recurrence"))

    def rule(self, data):
        pattern, limits = data["recurrence"]["pattern"], data["recurrence"]["range"]
        every = {"daily": "daily", "weekly": "weekly", "absoluteMonthly": "monthly", "absoluteYearly": "yearly"}
        until = date.fromisoformat(limits["endDate"]) if limits["type"] == "endDate" else None
        return every[pattern["type"]], until

    def occurrence_id(self, item, start):
        return f"{item.id}.{start.astimezone(UTC):%Y%m%dT%H%M%S}"

    def show(self, item, start=None, data=None, prefer=""):
        data = copy.deepcopy(data if data is not None else item.data)
        zone = re.search(r'outlook\.timezone="([^"]+)"', prefer)
        zone = zone[1] if zone else "UTC"
        original = data["start"]["timeZone"]
        for name in ("start", "end"):
            # An all-day event keeps its dates in every zone.
            wall = datetime.fromisoformat(data[name]["dateTime"]) if data.get("isAllDay") \
                else parse(data[name]).astimezone(zone_rules(zone))
            data[name] = {"dateTime": wall.strftime("%Y-%m-%dT%H:%M:%S.0000000"), "timeZone": zone}
        body = data.get("body")
        if body and 'outlook.body-content-type="text"' in prefer:
            data["body"] = {"contentType": "text", "content": re.sub(r"<[^>]+>", "", body["content"])}
        version = str(item.version)
        if start is not None:
            data.pop("recurrence", None)
            # Not measured, so the harder case: only the series itself shows its transactionId.
            data.pop("transactionId", None)
            change = item.dates.get(start)
            version += f".{change['version'] if change else 1}"
        kind = "seriesMaster" if data.get("recurrence") else "singleInstance" if start is None \
            else "exception" if start in item.dates else "occurrence"
        return {"isOrganizer": True, "isAllDay": False, "isOnlineMeeting": False, "attendees": [],
                "isReminderOn": False, "reminderMinutesBeforeStart": 15,
                "organizer": {"emailAddress": {"name": "Me", "address": "me@example.com"}},
                "webLink": f"https://outlook.example.com/calendar/item/{item.id}", **data, "type": kind,
                "id": item.id if start is None else self.occurrence_id(item, start),
                "seriesMasterId": item.id if start is not None else None,
                "originalStartTimeZone": data.get("originalStartTimeZone", original), "originalEndTimeZone": original,
                "@odata.etag": f'W/"{version}"'}

    def handle(self, method, path, query, body, headers):
        prefer = headers.get("Prefer", "")
        if path[0] != "me":
            raise Failure(404)
        path = path[1:]
        if path == ["calendars"] and method == "GET":
            entries = [{"id": key, "name": each["name"], "canEdit": each["writable"], "isDefaultCalendar": each["main"]}
                       for key, each in self.calendars.items()]
            return 200, self.paged("/me/calendars", entries, 100, query)
        if path[0] == "events" and len(path) == 2:
            calendar_id = next((key for key, each in self.calendars.items()
                                if any(path[1] == event_id or path[1].startswith(event_id + ".")
                                       for event_id in each["events"])), None)
            return self.one(method, calendar_id, path[1], body, headers, prefer)
        if path[0] != "calendars" or len(path) not in (2, 3, 4):
            raise Failure(404)
        calendar = self.calendar(path[1])
        if len(path) == 2 and method == "GET":
            return 200, {"id": path[1], "name": calendar["name"], "canEdit": calendar["writable"]}
        base = f"/me/calendars/{quote(path[1], safe='')}/{path[2] if len(path) > 2 else ''}"
        if path[2:] == ["calendarView"] and method == "GET":
            limits = [datetime.fromisoformat(query[name]) for name in ("startDateTime", "endDateTime")]
            limits = [each if each.tzinfo else each.replace(tzinfo=UTC) for each in limits]
            events = [self.show(*each, prefer) for each in self.in_range(path[1], *limits)]
            return 200, self.paged(base, events, 10, query)
        if path[2:] == ["events"] and method == "GET":
            return 200, self.paged(base, self.list(calendar, query, prefer), 10, query)
        if path[2:] == ["events"] and method == "POST":
            return 201, self.create(path[1], calendar, body, prefer)
        if len(path) == 4 and path[2] == "events":
            return self.one(method, path[1], path[3], body, headers, prefer)
        raise Failure(404)

    def paged(self, path, items, default, query):
        items, following = self.page(items, int(query.get("$top", default)), {"page": query.get("$skiptoken", "0")})
        reply = {"value": items}
        if following:
            reply["@odata.nextLink"] = f"{self.fake.paging_address or self.fake.microsoft}{path}?" + urlencode({**query, "$skiptoken": following})
        return reply

    def list(self, calendar, query, prefer):
        """Single events and series; only comparisons of start/dateTime can be used as a filter."""
        shown = [self.show(item, prefer=prefer) for item in calendar["events"].values() if not item.deleted]
        for condition in filter(None, query.get("$filter", "").split(" and ")):
            found = re.fullmatch(r"start/dateTime (ge|le|gt|lt) '([^']+)'", condition)
            if not found:
                raise Failure(400)
            limit = datetime.fromisoformat(found[2]).replace(tzinfo=UTC)
            compare = {"ge": lambda a: a >= limit, "le": lambda a: a <= limit,
                       "gt": lambda a: a > limit, "lt": lambda a: a < limit}[found[1]]
            shown = [each for each in shown if compare(parse(each["start"]))]
        return shown

    def create(self, calendar_id, calendar, body, prefer):
        if not calendar["writable"]:
            raise Failure(403)
        # Measured only for the same request twice in a row, so any other change ends it.
        last = calendar["events"].get(calendar.get("last_created"))
        if last and not last.deleted and body.get("transactionId") and last.data.get("transactionId") == body["transactionId"]:
            return self.show(last, prefer=prefer)
        item = self.add(calendar_id, {key: value for key, value in body.items() if key != "id"})
        calendar["last_created"] = item.id
        return self.show(item, prefer=prefer)

    def one(self, method, calendar_id, event_id, body, headers, prefer):
        if calendar_id is None:
            raise Failure(404)
        item, start, offset = self.find(calendar_id, event_id)
        data = self.occurrence(item, start, offset) if start else item.data
        if item.deleted or data is None:
            raise Failure(404)
        if method == "GET":
            return 200, self.show(item, start, data, prefer)
        if not self.calendar(calendar_id)["writable"]:
            raise Failure(403)
        self.calendar(calendar_id).pop("last_created", None)
        if method == "DELETE":
            # An outdated If-Match is ignored here, unlike everywhere else.
            if start:
                item.dates[start] = {"data": None, "version": 1}
            else:
                item.deleted = True
            return 204, None
        if method != "PATCH":
            raise Failure(404)
        if headers.get("If-Match") not in (None, "*", self.show(item, start, data)["@odata.etag"]):
            raise Failure(412)
        if start:
            self.write_date(item, start, offset, body)
        else:
            self.write_series(item, body)
            item.version += 1
        return 200, self.show(item, start, self.occurrence(item, start, offset) if start else item.data, prefer)


class FakeProvider:
    def __init__(self):
        self.lock = threading.Lock()
        self.tokens = {"marker-token-1"}
        self.page_size = None
        # Set this to let Microsoft's paging links lead to another host.
        self.paging_address = None
        self.requests = []
        self.writes = []
        self.faults = []
        self.providers = {"google": Google(self), "ms_graph": Microsoft(self)}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self.server.daemon_threads = True
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        self.google = self.address + "/calendar/v3"
        self.microsoft = self.address + "/v1.0"

    def __enter__(self):
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

    def add_calendar(self, provider, calendar_id, name, writable=True, main=False, default_reminders=()):
        """`default_reminders` are Google's, for example {"method": "popup", "minutes": 10}."""
        self.providers[provider].calendars[calendar_id] = {"name": name, "writable": writable, "main": main, "events": {},
                                                           "default_reminders": list(default_reminders)}

    def remove_calendar(self, provider, calendar_id):
        del self.providers[provider].calendars[calendar_id]

    def add_event(self, provider, calendar_id, data):
        """Store an event as if made elsewhere, and return its ID. `writes` does not record it."""
        with self.lock:
            return self.providers[provider].add(calendar_id, data).id

    def change_event(self, provider, calendar_id, event_id, changes):
        """Change an event as if done elsewhere. None deletes it."""
        with self.lock:
            self.providers[provider].one("DELETE" if changes is None else "PATCH", calendar_id, event_id, changes or {},
                                         {}, *([""] if provider == "ms_graph" else []))

    def event(self, provider, calendar_id, event_id):
        """The event as the provider shows it now, or None when it was deleted."""
        with self.lock:
            try:
                data = self.providers[provider].one("GET", calendar_id, event_id, {}, {},
                                                    *([""] if provider == "ms_graph" else []))[1]
            except Failure:
                return None
        return None if data.get("status") == "cancelled" else data

    def fault(self, status=None, method=None, path="", delay=0, drop=False, cut=None, reply=None, headers=None, reason=None, times=1):
        """Disturb the next matching requests.

        `status` answers without applying the request, `delay` waits before handling it, and `drop` applies it
        and then closes the connection without an answer. `cut` sends half of the answer, waits that many seconds
        and then closes the connection. `reply` takes the place of a successful answer. Without any of them the
        fault only uses up one request, so that a later one can be disturbed.
        """
        with self.lock:
            self.faults += [{"status": status, "method": method, "path": path, "delay": delay, "drop": drop, "cut": cut,
                             "reply": reply, "headers": headers or {}, "reason": reason} for _ in range(times)]

    def _take_fault(self, method, path):
        for fault in self.faults:
            if fault["method"] in (None, method) and fault["path"] in path:
                self.faults.remove(fault)
                return fault
        return None

    def respond(self, method, target, headers, body):
        """Return (status, headers, JSON or None, when to cut the answer), or None to drop it."""
        url = urlsplit(target)
        with self.lock:
            record = {"method": method, "path": unquote(url.path), "query": dict_of(url.query), "headers": dict(headers),
                      "body": body, "status": None}
            self.requests.append(record)
            if method != "GET":
                self.writes.append(record)
            fault = self._take_fault(method, unquote(url.path)) or {}
        time.sleep(fault.get("delay", 0))
        google = url.path.startswith("/calendar/v3/")
        with self.lock:
            try:
                if fault.get("status"):
                    raise Failure(fault["status"], fault["reason"], fault["headers"])
                if headers.get("Authorization", "").removeprefix("Bearer ") not in self.tokens:
                    raise Failure(401)
                if not google and not url.path.startswith("/v1.0/"):
                    raise Failure(404)
                parts = [unquote(part) for part in url.path.split("/")[3 if google else 2:]]
                provider = self.providers["google" if google else "ms_graph"]
                status, reply = provider.handle(method, parts, record["query"], body, headers)
                sent = {}
                reply = reply if fault.get("reply") is None else fault["reply"]
            except Failure as failure:
                status, sent = failure.status, failure.headers
                reply = _error(google, status, failure.reason)
            except (KeyError, ValueError, TypeError):
                status, sent, reply = 400, {}, _error(google, 400, None)
            record["status"] = status
        return None if fault.get("drop") else (status, sent, reply, fault.get("cut"))


def dict_of(query):
    return {name: values[0] for name, values in parse_qs(query, keep_blank_values=True).items()}


def _error(google, status, reason):
    if google:
        reason = reason or GOOGLE_REASONS.get(status, "backendError")
        return {"error": {"code": status, "message": reason, "errors": [{"reason": reason, "message": reason}]}}
    code = reason or GRAPH_CODES.get(status, "ServiceUnavailable")
    return {"error": {"code": code, "message": code}}


def _handler(fake):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def handle_request(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                body = None
            answer = fake.respond(self.command, self.path, self.headers, body)
            if answer is None:
                self.close_connection = True
                return
            status, headers, reply, cut = answer
            content = b"" if reply is None else json.dumps(reply).encode()
            try:
                self.send_response(status)
                for name, value in {"Content-Type": "application/json", **headers, "Content-Length": len(content)}.items():
                    self.send_header(name, str(value))
                self.end_headers()
                self.wfile.write(content if cut is None else content[:len(content) // 2])
                if cut is not None:
                    time.sleep(cut)
                    self.close_connection = True
            except (BrokenPipeError, ConnectionResetError):
                # The client gave up during a delay.
                pass

        do_GET = do_POST = do_PATCH = do_DELETE = handle_request

        def log_message(self, *_):
            pass

    return Handler
