"""Google Calendar v3, converted to the event shape of model.py."""
from html import escape, unescape
from html.parser import HTMLParser
import re
from urllib.parse import quote
import model
from transport import ProviderError, expected_answer, own_answer, read_pages

ADDRESS = "https://www.googleapis.com/calendar/v3"
WRITER_ROLES = ("owner", "writer")
TAG = re.compile(r"</?(?:a|b|br|div|em|font|h[1-6]|hr|html-blob|i|li|ol|p|s|span|strong|sub|sup|table|tbody|td|th|tr|u|ul)\b[^<>]*>",
                 re.IGNORECASE)
ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z]+\d*);", re.IGNORECASE)
BLOCKS = ("div", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "table", "tr", "ul")


class Google:
    checks_before_delete = False
    # A new event has an ID of our own, so a second request cannot make a second event.
    creates_once = True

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
            item = self.transport.get(_event_path(calendar_id, event_id))
            return None if item.get("status") == "cancelled" else _event(item)

    series = event

    def default_reminders(self, calendar_id):
        """The minutes of the calendar's default popup reminders."""
        with expected_answer():
            return _popups(self._default_entries(calendar_id))

    def check_access(self, calendar_id):
        """Raise a ProviderError when the calendar cannot be read."""
        self.transport.get(f"/calendars/{quote(calendar_id, safe='')}")

    def created(self, calendar_id, create_id, _sent):
        """The event made with this ID, or None when it never arrived. The code `deleted` means deleted since then."""
        try:
            found = self.event(calendar_id, create_id)
        except ProviderError as error:
            if error.status != 404:
                raise
            self.check_access(calendar_id)
            return None
        if found is None:
            raise ProviderError("deleted")
        return found

    def create(self, calendar_id, create_id, wanted):
        body = {"id": create_id, **_body(wanted)}
        if wanted["repeat"]:
            body["recurrence"] = [_rule(wanted)]
        with expected_answer():
            return _event(own_answer(self.transport.write("POST", _path(calendar_id), body, {"sendUpdates": "none"}), "id", create_id))

    def update(self, calendar_id, event_id, version, wanted, guests, _series):
        """Change the `wanted` fields of exactly this version. Guests are told, unless it is only the reminder."""
        body = _body(wanted)
        if wanted.get("reminders") is not None:
            with expected_answer():
                body["reminders"]["overrides"] += self._mail_reminders(calendar_id, event_id)
        notify = guests and set(wanted) != {"reminders"}
        with expected_answer():
            answer = self.transport.write("PATCH", _event_path(calendar_id, event_id), body, _notice(notify), {"If-Match": version})
            return _event(own_answer(answer, "id", event_id))

    def delete(self, calendar_id, event_id, version, guests):
        self.transport.write("DELETE", _event_path(calendar_id, event_id), None, _notice(guests), {"If-Match": version})

    def _mail_reminders(self, calendar_id, event_id):
        """The event's e-mail reminders, which this app does not show and a new list would remove."""
        own = self.transport.get(_event_path(calendar_id, event_id)).get("reminders") or {}
        entries = self._default_entries(calendar_id) if own.get("useDefault") else own.get("overrides") or []
        return [{"method": "email", "minutes": each["minutes"]} for each in entries if each["method"] == "email"]

    def _default_entries(self, calendar_id):
        return self.transport.get(f"/users/me/calendarList/{quote(calendar_id, safe='')}").get("defaultReminders") or []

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


def _event_path(calendar_id, event_id):
    return f"{_path(calendar_id)}/{quote(event_id, safe='')}"


def _notice(notify):
    return {"sendUpdates": "all" if notify else "none"}


def _body(wanted):
    """The wanted fields in Google's form."""
    body = {name: wanted[field] for field, name in (("title", "summary"), ("location", "location")) if field in wanted}
    if "notes" in wanted:
        body["description"] = _as_text(wanted["notes"])
    if "starts" in wanted:
        body.update(start=_side(wanted, "starts"), end=_side(wanted, "ends"))
    if "reminders" in wanted:
        minutes = wanted["reminders"]
        # Google refuses default reminders together with a list.
        body["reminders"] = {"useDefault": True, "overrides": None} if minutes is None \
            else {"useDefault": False, "overrides": [{"method": "popup", "minutes": each} for each in minutes]}
    return body


def _side(wanted, name):
    # Null removes what an event had before it became an all-day event or stopped being one.
    if wanted["all_day"]:
        return {"date": wanted[name], "dateTime": None, "timeZone": None}
    wall = model.instant(wanted[name]).astimezone(model.zone_info(wanted["zone"]))
    return {"date": None, "dateTime": wall.isoformat(), "timeZone": wanted["zone"]}


def _rule(wanted):
    """The repeat rule. A timed event needs its limit as the last instant of the last day, an all-day one as a date."""
    rule = {"day": "DAILY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}[wanted["repeat"]["every"]]
    until = wanted["repeat"]["until"]
    if until is None:
        return f"RRULE:FREQ={rule}"
    if wanted["all_day"]:
        return f"RRULE:FREQ={rule};UNTIL={until.replace('-', '')}"
    following = (model.date.fromisoformat(until) + model.DAY).isoformat()
    last = model.instant(model.day_start(following, wanted["zone"])) - model.timedelta(seconds=1)
    return f"RRULE:FREQ={rule};UNTIL={last:%Y%m%dT%H%M%SZ}"


def _as_text(notes):
    """Google shows notes as HTML, so what looks like it has to be written in another way."""
    return escape(notes, quote=False) if TAG.search(notes) or ENTITY.search(notes) else notes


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
    return None if entries is None else _popups(entries)


def _popups(entries):
    return sorted({each["minutes"] for each in entries if each["method"] == "popup"})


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
