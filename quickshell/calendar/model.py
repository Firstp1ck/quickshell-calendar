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

TEXTS = ("title", "location", "notes")
TIMES = ("all_day", "starts", "ends", "zone")
LOCAL_TIMES = ("all_day", "start_date", "start_time", "end_date", "end_time")
EDITOR_FIELDS = (*TEXTS, *LOCAL_TIMES, "repeat")
REPEATS = ("day", "week", "month", "year")
MAX_TEXT = 100_000
DAY = timedelta(days=1)

VIEW_ONLY = {
    "read_only_calendar": "You can only read this calendar.",
    "other_organizer": "Someone else organises this event.",
    "special_type": "This kind of event can only be changed in the browser.",
    "locked": "This event is locked.",
    "online_meeting": "The notes hold the online meeting details and can only be changed in the browser.",
}

EVENT_DEFAULTS = {
    "zone": None, "title": "", "location": "", "notes": "", "notes_formatted": False, "series_id": None,
    "view_only": None, "notes_view_only": None, "guests": 0, "organizer": None, "link": None,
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


def now():
    return utc_text(datetime.now(timezone.utc))


def is_zone(name):
    try:
        ZoneInfo(name)
        return True
    except (OSError, ValueError, TypeError):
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
    return instant(text).astimezone(ZoneInfo(zone)).strftime("%Y-%m-%dT%H:%M")


def local_to_utc(day, clock, zone, field="start_time"):
    """Convert local wall time. A repeated time in autumn means the first one."""
    wall = datetime.combine(day, clock)
    try:
        moment = wall.replace(tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)
        exists = moment.astimezone(ZoneInfo(zone)).replace(tzinfo=None) == wall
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
    wall = datetime.combine(date.fromisoformat(day), time(), ZoneInfo(zone))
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


def read_fields(fields, zone):
    """Check the editor's fields and convert them into stored form."""
    if not isinstance(fields, dict) or not set(EDITOR_FIELDS) <= set(fields):
        raise Invalid(None, "The event is incomplete.")
    for name in TEXTS:
        value = fields[name]
        if not isinstance(value, str) or len(value) > MAX_TEXT or "\0" in value:
            raise Invalid(name, "This text cannot be saved.")
    if type(fields["all_day"]) is not bool:
        raise Invalid("all_day", "All-day must be on or off.")
    first, last = read_day(fields["start_date"], "start_date"), read_day(fields["end_date"], "end_date")
    if last < first:
        raise Invalid("end_date", "The end is before the start.")
    result = {name: fields[name] for name in TEXTS}
    if fields["all_day"]:
        if last == date.max:
            raise Invalid("end_date", "This date is out of range.")
        times = {"starts": first.isoformat(), "ends": (last + DAY).isoformat(), "zone": None}
    else:
        times = {"starts": local_to_utc(first, _clock(fields["start_time"], "start_time"), zone, "start_time"),
                 "ends": local_to_utc(last, _clock(fields["end_time"], "end_time"), zone, "end_time"), "zone": zone}
        _check_order(times)
    return {**result, "all_day": fields["all_day"], **times, "repeat": _repeat(fields["repeat"], first)}


def _check_order(times):
    if times["ends"] < times["starts"]:
        raise Invalid("end_time", "The end is before the start.")


def changes(event, seen, fields, zone):
    """The stored fields the user changed, comparing the editor's fields with the event they opened.

    Times always travel together. A side the user left alone keeps its exact instant,
    because its wall time may name two instants in autumn.
    """
    wanted, before = read_fields(fields, zone), read_fields(seen, zone)
    changed = {name: wanted[name] for name in (*TEXTS, "repeat") if wanted[name] != before[name]}
    if all(fields[name] == seen[name] for name in LOCAL_TIMES):
        return changed
    times = {name: wanted[name] for name in TIMES}
    if not times["all_day"] and not event["all_day"]:
        current = local_times(event, zone)
        for side, stored in (("start", "starts"), ("end", "ends")):
            if all(fields[f"{side}_{part}"] == current[f"{side}_{part}"] for part in ("date", "time")):
                times[stored] = event[stored]
        if is_zone(event["zone"]):
            times["zone"] = event["zone"]
        _check_order(times)
    return {**changed, **times}


def as_seen(event, seen, zone):
    """The event as the user opened it, even when a newer version was stored in the meantime."""
    if not isinstance(seen, dict) or not isinstance(seen.get("version"), str):
        raise Invalid(None, "The opened event is incomplete.")
    if seen["version"] == event["version"]:
        return dict(event)
    before = read_fields(seen, zone)
    result = {**event, "version": seen["version"], **{name: before[name] for name in TEXTS}}
    if any(seen[name] != value for name, value in local_times(event, zone).items()):
        result.update({name: before[name] for name in TIMES})
    return result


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
    """Move a start by wall-clock minutes in the series' own zone; the end follows its length."""
    begin = instant(starts)
    wall = begin.astimezone(ZoneInfo(zone)).replace(tzinfo=None)
    moved = wall + timedelta(minutes=start_minutes)
    if moved.date() != wall.date():
        raise Invalid("start_time", "A series cannot be moved across midnight.")
    # An unchanged start keeps its instant when its wall time is repeated in autumn.
    new_starts = local_to_utc(moved.date(), moved.time(), zone) if start_minutes else utc_text(begin)
    length = instant(ends) - begin + timedelta(minutes=end_minutes - start_minutes)
    if length < timedelta(0):
        raise Invalid("end_time", "The end is before the start.")
    return new_starts, utc_text(instant(new_starts) + length)
