"""Microsoft Graph v1.0 calendars, converted to the event shape of model.py."""
from datetime import datetime
from urllib.parse import quote
import model
from transport import expected_answer, read_pages

ADDRESS = "https://graph.microsoft.com/v1.0"
FIELDS = ("id", "subject", "body", "location", "start", "end", "isAllDay", "originalStartTimeZone", "seriesMasterId",
          "isOrganizer", "organizer", "attendees", "isOnlineMeeting", "webLink", "transactionId",
          "isReminderOn", "reminderMinutesBeforeStart", "isCancelled")
UTC_ZONE = "tzone://Microsoft/Utc"
# Times come in UTC, because a wall time in the hour that repeats in autumn would name two instants.
HEADERS = {"Prefer": 'outlook.timezone="UTC", outlook.body-content-type="text"'}


class Microsoft:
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
        """One event, one date of a series, or a series itself. None means it was cancelled.

        A deleted one is a ProviderError with status 404. The zone of a series can be a custom one,
        for which model.is_zone() is false.
        """
        with expected_answer():
            item = self.transport.get(_event_path(calendar_id, event_id), {"$select": ",".join(FIELDS)}, HEADERS)
            return None if item.get("isCancelled") else _event(item)

    series = event

    def create_id(self, calendar_id, series_id):
        """The transactionId of a series, for dates that came without it."""
        return self.transport.get(_event_path(calendar_id, series_id), {"$select": "id,transactionId"}).get("transactionId")

    def _pages(self, path, query, headers):
        # A paging link already holds the query, but the headers have to be sent again.
        return read_pages(lambda link: self.transport.get(link or path, None if link else query, headers),
                          "value", "@odata.nextLink")


def _path(calendar_id):
    return f"/me/calendars/{quote(calendar_id, safe='')}"


def _event_path(calendar_id, event_id):
    return f"{_path(calendar_id)}/events/{quote(event_id, safe='')}"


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
