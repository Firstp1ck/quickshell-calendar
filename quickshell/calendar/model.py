"""Event shape, editor validation, and all date and zone maths.

A stored event holds `starts` and `ends` as UTC instants ("2026-03-02T08:00:00Z"),
or as dates with an exclusive end when `all_day` is true. The protocol uses local
dates and times instead, and an inclusive end date for all-day events.
"""
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo
from windows_zones import WINDOWS_ZONES

TEXTS = ("title", "location", "notes")
TIMES = ("all_day", "starts", "ends", "zone")
LOCAL_TIMES = ("all_day", "start_date", "start_time", "end_date", "end_time")
EDITOR_FIELDS = (*TEXTS, *LOCAL_TIMES, "repeat", "reminders")
REPEATS = ("day", "week", "month", "year")
MAX_TEXT = 100_000
# Google's documented limits.
MAX_REMINDERS, MAX_REMINDER_MINUTES = 5, 40_320
DAY = timedelta(days=1)

VIEW_ONLY = {
    "read_only_calendar": "You can only read this calendar.",
    "other_organizer": "Someone else organises this event.",
    "special_type": "This kind of event can only be changed in the browser.",
    "locked": "This event is locked.",
    "unknown_rule": "This event repeats in a way that this calendar does not know, so it cannot be changed here.",
    "online_meeting": "The notes hold the online meeting details and can only be changed in the browser.",
}

EVENT_DEFAULTS = {
    "zone": None, "title": "", "location": "", "notes": "", "notes_formatted": False, "series_id": None,
    "view_only": None, "notes_view_only": None, "guests": 0, "organizer": None, "link": None,
    # The ID a new event was created with: Google's own event or series ID, Microsoft's transactionId.
    "create_id": None,
    # Minutes before the start; a negative number means that many minutes after the start. None means
    # the calendar's default, whose minutes an answer about a single event does not say.
    "reminders": [],
}
EVENT_FIELDS = ("provider_event_id", "version", "all_day", "starts", "ends", *EVENT_DEFAULTS)


class Invalid(ValueError):
    """A value from the editor cannot be used. `field` names the editor field."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def event(**values):
    """Build a complete event from provider data."""
    result = {**EVENT_DEFAULTS, **values}
    if set(result) != set(EVENT_FIELDS):
        raise TypeError(f"Unexpected or missing event fields: {sorted(set(result) ^ set(EVENT_FIELDS))}")
    for name in ("view_only", "notes_view_only"):
        if result[name] is not None and result[name] not in VIEW_ONLY:
            raise ValueError(f"Unknown reason for {name}")
    if result["all_day"]:
        first = date.fromisoformat(result["starts"])
        # Imported events exist whose exclusive end equals their start.
        last = max(date.fromisoformat(result["ends"]), first + DAY)
        result["starts"], result["ends"] = first.isoformat(), last.isoformat()
    else:
        start = instant(result["starts"])
        result["starts"], result["ends"] = utc_text(start), utc_text(max(start, instant(result["ends"])))
    if result["reminders"] is not None:
        if any(type(minutes) is not int for minutes in result["reminders"]):
            raise ValueError("A reminder needs whole minutes")
        result["reminders"] = sorted(set(result["reminders"]))
    result["link"] = safe_link(result["link"])
    return result


def key(*parts):
    """A stable, opaque ID that reveals neither addresses nor provider IDs."""
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:24]


def safe_link(link):
    return link if isinstance(link, str) and re.fullmatch(r"https://[^\s\x00-\x20\x7f-\x9f]+", link) else None


# Instants and zones

def utc_text(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def instant(text):
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("An instant needs an offset")
    return moment.replace(microsecond=0)


def protection(event, wanted):
    """Why an edit of `event` that writes the `wanted` fields is not allowed, or None. A delete has no wanted fields."""
    return event["view_only"] or (event["notes_view_only"] if wanted and "notes" in wanted else None)


def now():
    return utc_text(datetime.now(timezone.utc))


def zone_info(name):
    """The rules of a zone. Outlook also stores Windows names, which are kept as they are to be sent back."""
    return ZoneInfo(WINDOWS_ZONES.get(name, name))


def is_zone(name):
    try:
        zone_info(name)
        return True
    except (KeyError, OSError, ValueError, TypeError):
        return False


def local_zone():
    """The name of the system's zone, for example Europe/Zurich."""
    name = os.environ.get("TZ", "").removeprefix(":")
    if name and is_zone(name):
        return name
    if not Path("/etc/localtime").exists():
        return "UTC"
    _, found, name = str(Path("/etc/localtime").resolve()).partition("/zoneinfo/")
    if found and is_zone(name):
        return name
    try:
        name = Path("/etc/timezone").read_text().strip()
    except OSError:
        name = ""
    if is_zone(name):
        return name
    raise RuntimeError("The system time zone has no known name.")


def local_minute(text, zone):
    """A UTC instant as local wall time without an offset, for example 2026-03-02T09:00."""
    return instant(text).astimezone(zone_info(zone)).strftime("%Y-%m-%dT%H:%M")


def local_to_utc(day, clock, zone, field="start_time", fold=0):
    """Convert local wall time. A repeated time in autumn means the first one, or the second with fold=1."""
    wall = datetime.combine(day, clock).replace(fold=fold)
    try:
        moment = wall.replace(tzinfo=zone_info(zone)).astimezone(timezone.utc)
        exists = moment.astimezone(zone_info(zone)).replace(tzinfo=None) == wall
    except OverflowError:
        raise Invalid(field, "This date is out of range.") from None
    if not exists:
        raise Invalid(field, f"{clock:%H:%M} does not exist on {day}, because the clocks change.")
    return utc_text(moment)


def local_times(event, zone):
    """The editor's view of an event's times."""
    if event["all_day"]:
        last = date.fromisoformat(event["ends"]) - DAY
        return {"all_day": True, "start_date": event["starts"], "start_time": None,
                "end_date": last.isoformat(), "end_time": None}
    start, end = local_minute(event["starts"], zone), local_minute(event["ends"], zone)
    return {"all_day": False, "start_date": start[:10], "start_time": start[11:],
            "end_date": end[:10], "end_time": end[11:]}


# Months and ranges

def month_range(month):
    """The UTC instants read for a month: the whole month and one more day on each side."""
    first = datetime.strptime(month, "%Y-%m").replace(tzinfo=timezone.utc)
    following = (first + 31 * DAY).replace(day=1)
    return utc_text(first - DAY), utc_text(following + DAY)


def months_between(first, end):
    """The months touched by the days from `first` up to but not including `end`."""
    last = date.fromisoformat(end) - DAY
    month = date.fromisoformat(first).replace(day=1)
    months = []
    while month <= last:
        months.append(month.isoformat()[:7])
        month = (month + 31 * DAY).replace(day=1)
    return months


def months_of(event):
    """The months whose read range holds the event."""
    starts, ends = event["starts"], event["ends"]
    if event["all_day"]:
        starts, ends = starts + "T00:00:00Z", ends + "T00:00:00Z"
    around = months_between((instant(starts) - DAY).date().isoformat(), (instant(ends) + 2 * DAY).date().isoformat())
    return [month for month in around if _touches(starts, ends, *month_range(month))]


def _touches(starts, ends, first, end):
    return starts < end and (ends > first or starts == ends == first)


def overlaps(event, first, end, zone):
    """Whether an event touches the local days from `first` up to but not including `end`."""
    if event["all_day"]:
        return _touches(event["starts"], event["ends"], first, end)
    return _touches(event["starts"], event["ends"], day_start(first, zone), day_start(end, zone))


def day_start(day, zone):
    """The first instant of a local day; some zones skip midnight when clocks change."""
    wall = datetime.combine(date.fromisoformat(day), time(), zone_info(zone))
    return utc_text(wall)


# What the editor sends

def read_day(value, field):
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", value, re.ASCII):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise Invalid(field, "Enter a valid date.")


def _clock(value, field):
    if isinstance(value, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value, re.ASCII):
        return time.fromisoformat(value)
    raise Invalid(field, "Enter a time from 00:00 to 23:59.")


def _repeat(value, first):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"every", "until"} or value["every"] not in REPEATS:
        raise Invalid("repeat", "Choose daily, weekly, monthly or yearly.")
    if value["until"] is not None and read_day(value["until"], "repeat") < first:
        raise Invalid("repeat", "The last day is before the first day.")
    return {"every": value["every"], "until": value["until"]}


def _reminders(value):
    if value is None:
        return None
    if not isinstance(value, list) or any(type(each) is not int or not 0 <= each <= MAX_REMINDER_MINUTES for each in value):
        raise Invalid("reminders", "A reminder can be at most four weeks before the start.")
    if len(set(value)) > MAX_REMINDERS:
        raise Invalid("reminders", f"An event can have at most {MAX_REMINDERS} reminders.")
    return sorted(set(value))


def _read_texts(fields):
    if not isinstance(fields, dict) or not set(EDITOR_FIELDS) <= set(fields):
        raise Invalid(None, "The event is incomplete.")
    for name in TEXTS:
        value = fields[name]
        if not isinstance(value, str) or len(value) > MAX_TEXT or "\0" in value:
            raise Invalid(name, "This text cannot be saved.")
    if type(fields["all_day"]) is not bool:
        raise Invalid("all_day", "All-day must be on or off.")
    return {name: fields[name] for name in TEXTS}


def _read_times(fields, zone, kept=None):
    """Convert the editor's times. `kept` holds the exact instants of sides the user left alone."""
    kept = kept or {}
    first, last = read_day(fields["start_date"], "start_date"), read_day(fields["end_date"], "end_date")
    if last < first:
        raise Invalid("end_date", "The end is before the start.")
    if fields["all_day"]:
        if last == date.max:
            raise Invalid("end_date", "This date is out of range.")
        return {"all_day": True, "starts": first.isoformat(), "ends": (last + DAY).isoformat(), "zone": None}
    starts = kept.get("starts") or local_to_utc(first, _clock(fields["start_time"], "start_time"), zone, "start_time")
    ends = kept.get("ends") or local_to_utc(last, _clock(fields["end_time"], "end_time"), zone, "end_time")
    if ends < starts:
        raise Invalid("end_time", "The end is before the start.")
    return {"all_day": False, "starts": starts, "ends": ends, "zone": zone}


def read_fields(fields, zone):
    """Check the fields of a new event and convert them into stored form."""
    texts, times = _read_texts(fields), _read_times(fields, zone)
    return {**texts, **times, "repeat": _repeat(fields["repeat"], read_day(fields["start_date"], "start_date")),
            "reminders": _reminders(fields["reminders"])}


def changes(event, seen, fields, zone):
    """The stored fields the user changed, comparing the editor's fields with `seen`, the event they opened.

    Times always travel together. A side the user left alone keeps the exact instant of `event`,
    because its wall time may name two instants in autumn.
    """
    wanted, before = _read_texts(fields), _read_texts(seen)
    changed = {name: wanted[name] for name in TEXTS if wanted[name] != before[name]}
    if fields["reminders"] != seen["reminders"]:
        changed["reminders"] = _reminders(fields["reminders"])
    moved = any(fields[name] != seen[name] for name in LOCAL_TIMES)
    if moved or fields["repeat"] != seen["repeat"]:
        # A moved start can also pass the last day of an unchanged rule.
        repeat = _repeat(fields["repeat"], read_day(fields["start_date"], "start_date"))
        if repeat != seen["repeat"]:
            changed["repeat"] = repeat
    if not moved:
        return changed
    kept = {}
    if not fields["all_day"] and not event["all_day"]:
        kept = {stored: event[stored] for side, stored in (("start", "starts"), ("end", "ends"))
                if all(fields[f"{side}_{part}"] == seen[f"{side}_{part}"] for part in ("date", "time"))}
    times = _read_times(fields, zone, kept)
    if not times["all_day"] and not event["all_day"] and is_zone(event["zone"]):
        times["zone"] = event["zone"]
    return {**changed, **times}


def as_seen(stored, seen, zone, version):
    """Rebuild the event the user opened from `seen`, when the stored event is another version.

    Only what never changes or was not shown comes from the stored event. A time that cannot be told
    apart in autumn can then differ from the provider's, which asks the user instead of overwriting.
    """
    texts = _read_texts(seen)
    first, last = read_day(seen["start_date"], "start_date"), read_day(seen["end_date"], "end_date")
    if seen["all_day"]:
        starts, ends = first.isoformat(), (last + DAY).isoformat()
    else:
        starts = local_to_utc(first, _clock(seen["start_time"], "start_time"), zone)
        clock = _clock(seen["end_time"], "end_time")
        ends = local_to_utc(last, clock, zone, "end_time")
        if ends < starts:
            ends = local_to_utc(last, clock, zone, "end_time", fold=1)
    try:
        reasons = {name: seen[name] and seen[name]["code"] for name in ("view_only", "notes_view_only")}
        return event(**texts, **reasons, version=version, all_day=seen["all_day"], starts=starts, ends=ends,
                     zone=None if seen["all_day"] else stored["zone"] or zone,
                     notes_formatted=bool(seen["notes_formatted"]), guests=int(seen["guests"]), organizer=seen["organizer"],
                     reminders=seen["reminders"],
                     **{name: stored[name] for name in ("provider_event_id", "series_id", "create_id", "link")})
    except (KeyError, TypeError, ValueError):
        raise Invalid(None, "The opened event is incomplete.") from None


# Series

def series_minutes(shown, fields):
    """How many minutes the user moved the start and the end of a series."""
    for name in ("all_day", "start_date", "end_date"):
        if fields.get(name) != shown[name]:
            raise Invalid(name, "The dates of a whole series cannot be changed.")
    if shown["all_day"]:
        return 0, 0
    minutes = []
    for name in ("start_time", "end_time"):
        new, old = _clock(fields.get(name), name), _clock(shown[name], name)
        minutes.append((new.hour - old.hour) * 60 + new.minute - old.minute)
    return tuple(minutes)


def shift_series(starts, ends, zone, start_minutes, end_minutes):
    """Move the start and the end by wall-clock minutes in the series' own zone. An unmoved side keeps its instant."""
    moved = []
    for moment, minutes, field in ((starts, start_minutes, "start_time"), (ends, end_minutes, "end_time")):
        if not minutes:
            moved.append(utc_text(instant(moment)))
            continue
        wall = instant(moment).astimezone(zone_info(zone)).replace(tzinfo=None, fold=0)
        target = wall + timedelta(minutes=minutes)
        if field == "start_time" and target.date() != wall.date():
            raise Invalid(field, "A series cannot be moved across midnight.")
        moved.append(local_to_utc(target.date(), target.time(), zone, field))
    if moved[1] < moved[0]:
        raise Invalid("end_time", "The end is before the start.")
    return tuple(moved)


def series_changes(series, seen, fields, zone):
    """Like changes() for a whole series: moved times are applied to the series' own start in its own zone."""
    minutes = series_minutes(seen, fields)
    changed = changes(series, seen, {**fields, **{name: seen[name] for name in LOCAL_TIMES}}, zone)
    if minutes != (0, 0):
        starts, ends = shift_series(series["starts"], series["ends"], series["zone"], *minutes)
        changed.update(all_day=False, starts=starts, ends=ends, zone=series["zone"])
    return changed
