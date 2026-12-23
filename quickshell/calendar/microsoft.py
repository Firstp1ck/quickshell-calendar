"""Microsoft Graph v1.0 calendars, converted to the event shape of model.py."""
from datetime import datetime
from urllib.parse import quote
import model
from transport import ProviderError, expected_answer, own_answer, read_pages

ADDRESS = "https://graph.microsoft.com/v1.0"
FIELDS = ("id", "subject", "body", "location", "start", "end", "isAllDay", "originalStartTimeZone", "seriesMasterId",
          "isOrganizer", "organizer", "attendees", "isOnlineMeeting", "webLink", "transactionId",
          "isReminderOn", "reminderMinutesBeforeStart", "isCancelled")
UTC_ZONE = "tzone://Microsoft/Utc"
# Times come in UTC, because a wall time in the hour that repeats in autumn would name two instants.
HEADERS = {"Prefer": 'outlook.timezone="UTC", outlook.body-content-type="text"'}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class Microsoft:
    # Graph ignores If-Match on a delete, so the sender has to compare the event right before it.
    checks_before_delete = True
    # A transactionId is only compared for a while, and not with deleted events.
    creates_once = False

    def __init__(self, transport):
        self.transport = transport

    def calendars(self):
        with expected_answer():
            return [{"provider_calendar_id": entry["id"], "name": entry.get("name") or "",
                     "writable": bool(entry.get("canEdit")), "main": bool(entry.get("isDefaultCalendar"))}
                    for entry in self._pages("/me/calendars", {"$top": 100}, {})]

    def events(self, calendar_id, first, end):
        """Every event that touches the instants from `first` to `end`, with repeats as single dates."""
        query = {"startDateTime": first, "endDateTime": end, "$top": 500, "$select": ",".join(FIELDS)}
        with expected_answer():
            return [_event(item) for item in self._pages(f"{_path(calendar_id)}/calendarView", query, HEADERS)
                    if not item.get("isCancelled")]

    def event(self, calendar_id, event_id):
        """One event or one date of a series. None means it was cancelled, or that a series took its place.

        A deleted one is a ProviderError with status 404.
        """
        return self._read(calendar_id, event_id, False)

    def series(self, calendar_id, event_id):
        """A series itself, or the single event that it was changed to. None and errors are those of event().

        The zone can be a custom one, for which model.is_zone() is false.
        """
        return self._read(calendar_id, event_id, True)

    def _read(self, calendar_id, event_id, may_repeat):
        with expected_answer():
            item = self.transport.get(_event_path(calendar_id, event_id), {"$select": ",".join((*FIELDS, "type"))}, HEADERS)
            gone = item.get("isCancelled") or item["type"] == "seriesMaster" and not may_repeat
            return None if gone else _event(item)

    def create_id(self, calendar_id, series_id):
        """The transactionId of a series, for dates that came without it."""
        return self.transport.get(_event_path(calendar_id, series_id), {"$select": "id,transactionId"}).get("transactionId")

    def check_access(self, calendar_id):
        """Raise a ProviderError when the calendar cannot be read."""
        self.transport.get(_path(calendar_id), {"$select": "id"})

    def created(self, calendar_id, create_id, sent):
        """The event made with this transactionId, or None. Graph has no filter for it, so the days around are listed."""
        first, end = (model.instant(sent["starts"] + "T00:00:00Z" * sent["all_day"]) + days * model.DAY for days in (-2, 2))
        query = {"$filter": f"start/dateTime ge '{first:%Y-%m-%dT%H:%M:%S}' and start/dateTime lt '{end:%Y-%m-%dT%H:%M:%S}'",
                 "$top": 100, "$select": ",".join(FIELDS)}
        with expected_answer():
            return next((_event(item) for item in self._pages(f"{_path(calendar_id)}/events", query, HEADERS)
                         if item.get("transactionId") == create_id and not item.get("isCancelled")), None)

    def create(self, calendar_id, create_id, wanted):
        body = {"transactionId": create_id, **_body(wanted)}
        if wanted["repeat"]:
            body["recurrence"] = _recurrence(wanted)
        with expected_answer():
            answer = self.transport.write("POST", f"{_path(calendar_id)}/events", body, headers=HEADERS)
            return _event(own_answer(answer, "transactionId", create_id))

    def update(self, calendar_id, event_id, version, wanted, _guests, series):
        """Change the `wanted` fields of exactly this version. Graph itself decides whether guests are told."""
        if series and "starts" in wanted and not wanted["all_day"] and wanted["zone"] != "UTC" \
                and "UTC" in (_side(wanted, name)["timeZone"] for name in ("starts", "ends")):
            # In UTC, the later dates of the series would no longer follow the clock changes.
            raise ProviderError("refused")
        with expected_answer():
            answer = self.transport.write("PATCH", _event_path(calendar_id, event_id), _body(wanted),
                                          headers={**HEADERS, "If-Match": version})
            return _event(own_answer(answer, "id", event_id))

    def delete(self, calendar_id, event_id, _version, _guests):
        self.transport.write("DELETE", _event_path(calendar_id, event_id))

    def _pages(self, path, query, headers):
        # A paging link already holds the query, but the headers have to be sent again.
        return read_pages(lambda link: self.transport.get(link or path, None if link else query, headers),
                          "value", "@odata.nextLink")


def _path(calendar_id):
    return f"/me/calendars/{quote(calendar_id, safe='')}"


def _event_path(calendar_id, event_id):
    return f"{_path(calendar_id)}/events/{quote(event_id, safe='')}"


def _body(wanted):
    """The wanted fields in Graph's form."""
    body = {}
    if "title" in wanted:
        body["subject"] = wanted["title"]
    if "location" in wanted:
        body["location"] = {"displayName": wanted["location"]}
    if "notes" in wanted:
        body["body"] = {"contentType": "text", "content": wanted["notes"]}
    if "starts" in wanted:
        body.update(isAllDay=wanted["all_day"], start=_side(wanted, "starts"), end=_side(wanted, "ends"))
    if wanted.get("reminders") is not None:
        body["isReminderOn"] = bool(wanted["reminders"])
        if wanted["reminders"]:
            body["reminderMinutesBeforeStart"], = wanted["reminders"]
    return body


def _side(wanted, name):
    if wanted["all_day"]:
        return {"dateTime": f"{wanted[name]}T00:00:00", "timeZone": model.local_zone()}
    zone = wanted["zone"]
    wall = model.instant(wanted[name]).astimezone(model.zone_info(zone))
    if wall.fold:
        # Graph takes a wall time without an offset, which would mean the first of two instants here.
        wall, zone = wall.astimezone(model.timezone.utc), "UTC"
    return {"dateTime": f"{wall:%Y-%m-%dT%H:%M:%S}", "timeZone": zone}


def _recurrence(wanted):
    zone = model.local_zone() if wanted["all_day"] else wanted["zone"]
    first = model.date.fromisoformat(model.local_times(wanted, zone)["start_date"])
    until = wanted["repeat"]["until"]
    pattern = {"day": {"type": "daily"},
               "week": {"type": "weekly", "daysOfWeek": [WEEKDAYS[first.weekday()]], "firstDayOfWeek": "monday"},
               "month": {"type": "absoluteMonthly", "dayOfMonth": first.day},
               "year": {"type": "absoluteYearly", "dayOfMonth": first.day, "month": first.month}}[wanted["repeat"]["every"]]
    limits = {"type": "endDate", "endDate": until} if until else {"type": "noEnd"}
    return {"pattern": {**pattern, "interval": 1},
            "range": {**limits, "startDate": first.isoformat(), "recurrenceTimeZone": zone}}


def _event(item):
    all_day = bool(item.get("isAllDay"))
    zone = item.get("originalStartTimeZone")
    own = item.get("isOrganizer") is not False
    organizer = (item.get("organizer") or {}).get("emailAddress") or {}
    # Graph gives text without saying whether the original has formatting, so assume that it has.
    notes = ((item.get("body") or {}).get("content") or "").replace("\r\n", "\n").strip()
    return model.event(
        provider_event_id=item["id"], version=item["@odata.etag"], all_day=all_day,
        starts=_moment(item["start"], all_day), ends=_moment(item["end"], all_day),
        zone=None if all_day else "UTC" if zone == UTC_ZONE else zone,
        title=item.get("subject") or "", location=(item.get("location") or {}).get("displayName") or "",
        notes=notes, notes_formatted=bool(notes), series_id=item.get("seriesMasterId"),
        view_only=None if own else "other_organizer", notes_view_only="online_meeting" if item.get("isOnlineMeeting") else None,
        guests=_guests(item, organizer), organizer=None if own else organizer.get("name") or organizer.get("address"),
        link=item.get("webLink"), create_id=item.get("transactionId"),
        reminders=[item["reminderMinutesBeforeStart"]] if item.get("isReminderOn") else [])


def _moment(value, all_day):
    # Graph writes seven digits of a second, and no offset.
    wall = datetime.fromisoformat(value["dateTime"][:19])
    return wall.date().isoformat() if all_day else model.local_to_utc(wall.date(), wall.time(), value["timeZone"])


def _guests(item, organizer):
    """Invited people, without rooms and the organizer."""
    address = (organizer.get("address") or "").lower()
    guests = [(each.get("emailAddress") or {}).get("address") or "" for each in item.get("attendees") or []
              if each.get("type") != "resource"]
    return sum(1 for guest in guests if not guest or guest.lower() != address)
