"""Google Calendar v3, converted to the event shape of model.py."""
from html import unescape
from html.parser import HTMLParser
import re
from urllib.parse import quote
import model
from transport import expected_answer, read_pages

ADDRESS = "https://www.googleapis.com/calendar/v3"
WRITER_ROLES = ("owner", "writer")
TAG = re.compile(r"</?(?:a|b|br|div|em|font|h[1-6]|hr|html-blob|i|li|ol|p|s|span|strong|sub|sup|table|tbody|td|th|tr|u|ul)\b[^<>]*>",
                 re.IGNORECASE)
ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z]+\d*);", re.IGNORECASE)
BLOCKS = ("div", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "table", "tr", "ul")


class Google:
    def __init__(self, transport):
        self.transport = transport

    def calendars(self):
        with expected_answer():
            return [{"provider_calendar_id": entry["id"], "name": entry.get("summaryOverride") or entry.get("summary") or "",
                     "writable": entry.get("accessRole") in WRITER_ROLES, "main": bool(entry.get("primary"))}
                    for entry in self._pages("calendar#calendarList", "/users/me/calendarList", {"maxResults": 250})]

    def events(self, calendar_id, first, end):
        """Every event that touches the instants from `first` to `end`, with repeats as single dates."""
        query = {"singleEvents": "true", "timeMin": first, "timeMax": end, "maxResults": 2500}
        replies = []
        with expected_answer():
            items = self._pages("calendar#events", _path(calendar_id), query, replies)
            defaults = replies[0].get("defaultReminders") or []
            return [_event(item, defaults) for item in items if item.get("status") != "cancelled"]

    def event(self, calendar_id, event_id):
        """One event, one date of a series, or a series itself. None means it was deleted."""
        with expected_answer():
            item = self.transport.get(f"{_path(calendar_id)}/{quote(event_id, safe='')}")
            return None if item.get("status") == "cancelled" else _event(item)

    series = event

    def _pages(self, kind, path, query, replies=None):
        """The items of every page. `replies` also gets the whole answers."""
        def read(token):
            reply = self.transport.get(path, {**query, **({"pageToken": token} if token else {})})
            if reply.get("kind") != kind:
                raise ValueError("another kind of answer")
            if replies is not None:
                replies.append(reply)
            # Google leaves out an empty list.
            return {"items": [], **reply}
        return read_pages(read, "items", "nextPageToken")


def _path(calendar_id):
    return f"/calendars/{quote(calendar_id, safe='')}/events"


def _event(item, defaults=None):
    """Convert one event. `defaults` are the calendar's default reminders, which only a range answer has."""
    start, end = item["start"], item["end"]
    all_day = "date" in start
    side = "date" if all_day else "dateTime"
    organizer = item.get("organizer") or {}
    own = not organizer or bool(organizer.get("self"))
    notes, formatted = plain_notes(item.get("description") or "")
    return model.event(
        provider_event_id=item["id"], version=item["etag"], all_day=all_day, starts=start[side], ends=end[side],
        zone=None if all_day else start.get("timeZone"), title=item.get("summary") or "",
        location=item.get("location") or "", notes=notes, notes_formatted=formatted,
        series_id=item.get("recurringEventId"), view_only=_view_only(item, own), guests=_guests(item, own),
        organizer=None if own else organizer.get("displayName") or organizer.get("email"),
        link=item.get("htmlLink"), create_id=item.get("recurringEventId") or item["id"],
        reminders=_reminders(item, defaults))


def _reminders(item, defaults):
    """The minutes of popup reminders, or None when the event uses defaults that are not known here."""
    own = item.get("reminders") or {}
    entries = defaults if own.get("useDefault") else own.get("overrides") or []
    return None if entries is None else [each["minutes"] for each in entries if each["method"] == "popup"]


def _view_only(item, own):
    if item.get("eventType", "default") != "default":
        return "special_type"
    if item.get("locked"):
        return "locked"
    return None if own else "other_organizer"


def _guests(item, own):
    """Invited people, without rooms and the organizer."""
    guests = [each for each in item.get("attendees") or []
              if not (each.get("resource") or each.get("organizer") or own and each.get("self"))]
    # Google can leave out the list of a large event.
    return max(len(guests), 1 if item.get("attendeesOmitted") else 0)


def plain_notes(text):
    """The notes as plain text, and whether they had formatting."""
    text = text.replace("\r\n", "\n")
    if not TAG.search(text):
        return ENTITY.sub(lambda found: unescape(found[0]), text), False
    reader = _Text()
    reader.feed(text)
    reader.close()
    return "".join(reader.parts).replace("\xa0", " ").strip(), True


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.link = None

    def handle_starttag(self, tag, attributes):
        if tag == "br":
            self.parts.append("\n")
        elif tag in BLOCKS:
            self._new_line()
        elif tag == "a":
            self.link = dict(attributes).get("href"), len(self.parts)

    def handle_endtag(self, tag):
        if tag in BLOCKS:
            self._new_line()
        elif tag == "a" and self.link:
            address, position = self.link
            self.link = None
            if address and address not in "".join(self.parts[position:]):
                self.parts.append(f" ({address})")

    def handle_data(self, data):
        self.parts.append(data)

    def _new_line(self):
        if self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")
