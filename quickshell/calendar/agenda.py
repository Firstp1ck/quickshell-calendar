"""The Waybar module: date and time as text, and a timeline of the next events as tooltip.

It only reads the database. The time is shown even when that fails.
"""
from datetime import datetime
from html import escape
import json
import locale
import os
import select
import sqlite3
import sys
import unicodedata
from helper import event_order, same_events
import model
from store import DATABASE, ReadOnlyStore, StoreError, data_folder

TEXT_FORMAT = "%a %d %b %Y | %H:%M"
# Bars line up only in a font where every character has the same width.
FONT = "JetBrainsMono Nerd Font, monospace"
DAYS_AHEAD = 31
MAX_EVENTS = 16
LABEL_CELLS = 7
BAR_CELLS = 38
MAX_COLORS = 6
CHECK_SECONDS = 2
LIGHT, DARK = "#ffffff", "#11111b"
GAP = "<span size='3pt'> </span>"
# Languages that write a day of the month with a dot.
DOTTED_DAYS = ("cs", "da", "de", "et", "fi", "hr", "nb", "nn", "sk", "sl")


def plain(text):
    """One line without control characters. Joiners stay, because emoji need them."""
    text = "".join(" " if character.isspace() else character for character in text)
    kept = (each for each in text if each == "\u200d" or unicodedata.category(each) not in ("Cc", "Cf", "Cs"))
    return " ".join("".join(kept).split())


def title(event):
    return plain(event["title"]) or "No title"


def clusters(text):
    """Split text into what is drawn as one character, each with its width in cells."""
    found = []
    for character in text:
        joins = character == "\u200d" or unicodedata.category(character) in ("Mn", "Me") \
            or "\U0001f3fb" <= character <= "\U0001f3ff" or "\u1160" <= character <= "\u11ff"
        flag = "\U0001f1e6" <= character <= "\U0001f1ff" and found and len(found[-1][0]) == 1 \
            and "\U0001f1e6" <= found[-1][0] <= "\U0001f1ff"
        if found and (joins or flag or found[-1][0].endswith("\u200d")):
            before, width = found[-1]
            # A flag has two letters, and U+FE0F asks for the wide picture of a character.
            found[-1] = before + character, 2 if flag or character == "\ufe0f" else width
        else:
            found.append((character, 2 if unicodedata.east_asian_width(character) in "WF" else 1))
    return found


def fit(text, cells):
    """Cut or pad text to exactly this many cells."""
    parts = clusters(text)
    width = sum(each for _, each in parts)
    if width <= cells:
        return text + " " * (cells - width)
    while width > cells - 1:
        width -= parts.pop()[1]
    return "".join(part for part, _ in parts) + "…" + " " * (cells - 1 - width)


def text_color(background):
    """Light or dark text, whichever has more contrast on the background."""
    def luminance(color):
        parts = [int(color[start:start + 2], 16) / 255 for start in (1, 3, 5)]
        red, green, blue = (part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue
    base = luminance(background)
    return LIGHT if 1.05 / (base + 0.05) >= (base + 0.05) / (luminance(DARK) + 0.05) else DARK


def heading(now):
    dotted = (locale.setlocale(locale.LC_TIME) or "").split("_")[0] in DOTTED_DAYS
    date = f"{now.day}{'.' if dotted else ''} {now:%B}"
    return f"<span size='13pt'><b>{escape(fit(f'{now:%a}'.upper(), LABEL_CELLS) + date)}</b></span>"


def next_days(events, now, zone):
    """The first days with events that have not ended, enough for MAX_EVENTS, as pairs of the day and its events."""
    moment = now.astimezone(model.timezone.utc)

    def ended(event):
        if event["all_day"]:
            return event["ends"] <= now.date().isoformat()
        # An event without a length is shown for one minute.
        shown = model.timedelta(minutes=event["starts"] == event["ends"])
        return model.instant(event["ends"]) + shown <= moment
    left = sorted((event for event in events if not ended(event)), key=lambda event: event_order(event, zone))
    # An appointment that is in several calendars is shown once, with the color of each account.
    left = [{**group[0], "colors": list(dict.fromkeys(event["color"] for event in group))} for group in same_events(left)]
    days = []
    for number in range(DAYS_AHEAD):
        day = now.date() + number * model.DAY
        inside = [event for event in left if model.overlaps(event, day.isoformat(), (day + model.DAY).isoformat(), zone)]
        if inside:
            days.append((day, inside))
        if sum(len(each) for _, each in days) >= MAX_EVENTS:
            break
    return days


def bar(event, day, zone):
    times = model.local_times(event, zone)
    # On later days of a long event its start time would be wrong.
    start = f" {times['start_time']} " if times["start_time"] and times["start_date"] == day.isoformat() else " "
    color, *others = event["colors"][:MAX_COLORS]
    name = escape(fit(title(event), BAR_CELLS - len(start) - len(others)))
    ends = "".join(f"<span background='{each}'> </span>" for each in others)
    return f"<span background='{color}' foreground='{text_color(color)}'>{start}<b>{name}</b></span>{ends}"


def tooltip(events, now, zone):
    days = next_days(events, now, zone)
    if not days:
        return message(now, f"No events in the next {DAYS_AHEAD} days")
    blocks, room = [], MAX_EVENTS
    for day, inside in days:
        ahead = (day - now.date()).days
        # From a week on, the weekday alone would name two days.
        label = "Today" if ahead == 0 else f"{day:%a}".upper() + (f" {day.day}" if ahead > 6 else "")
        bars = [bar(event, day, zone) for event in inside[:room]]
        room -= len(bars)
        labels = [label] + [""] * len(bars)
        blocks.append(f"\n{GAP}\n".join(escape(fit(name, LABEL_CELLS)) + each for name, each in zip(labels, bars)))
    more = sum(len(inside) for _, inside in days) - (MAX_EVENTS - room)
    if more:
        blocks.append(" " * LABEL_CELLS + f"+{more} more")
    return _page(now, f"\n{GAP}\n{GAP}\n".join(blocks))


def message(now, text):
    return _page(now, escape(text))


def _page(now, body):
    return f"<span font_family='{FONT}'>{heading(now)}\n<span size='5pt'> </span>\n{body}</span>"


def local_now():
    try:
        return datetime.now(model.zone_info(model.local_zone()))
    except (RuntimeError, OSError, KeyError, ValueError):
        return datetime.now().astimezone()


def read_tooltip(folder, now):
    if not (folder / DATABASE).exists():
        return message(now, "No calendar data yet. Open the calendar to set it up.")
    try:
        zone = model.local_zone()
        first = now.date()
        with ReadOnlyStore(folder) as store:
            events = store.upcoming(first.isoformat(), (first + DAYS_AHEAD * model.DAY).isoformat(), zone)
        return tooltip(events, now, zone)
    except (StoreError, OSError, sqlite3.Error, RuntimeError, ValueError, KeyError, TypeError) as exc:
        # The text of an error may hold event data, so only its type is logged.
        print(f"reading the calendar failed: {type(exc).__name__}", file=sys.stderr)
        return message(now, "The calendar cannot be read right now.")


def line(folder, now):
    return json.dumps({"text": escape(now.strftime(TEXT_FORMAT)), "tooltip": read_tooltip(folder, now)},
                      ensure_ascii=False).encode("utf-8", "replace") + b"\n"


def signature(folder):
    """A value that differs after another program changed or replaced the database."""
    found = []
    for name in (DATABASE, DATABASE + "-wal"):
        try:
            status = (folder / name).stat()
        except OSError:
            continue
        # Reading can create an empty -wal file, which is no change.
        if status.st_size:
            found.append((name, status.st_ino, status.st_mtime_ns, status.st_size))
    return found


def run(folder, output, now=local_now, wait=None):
    """Write a line now, at each full minute and after a change, until `wait` says that nobody listens."""
    wait = wait or (lambda seconds: _wait_for_end(output, seconds))
    shown = seen = None
    while True:
        moment, latest = now(), signature(folder)
        minute = moment.strftime("%Y-%m-%d %H:%M %z")
        if (minute, latest) != (shown, seen):
            output.write(line(folder, moment))
            output.flush()
            shown, seen = minute, latest
        if wait(min(CHECK_SECONDS, 60 - moment.second - moment.microsecond / 1e6)):
            return


def _wait_for_end(output, seconds):
    """Sleep, but return True as soon as the reader closes the pipe."""
    pipe = select.poll()
    pipe.register(output.fileno(), 0)
    return any(event & (select.POLLERR | select.POLLHUP) for _, event in pipe.poll(seconds * 1000))


def main():
    try:
        locale.setlocale(locale.LC_TIME, "")
    except locale.Error:
        pass
    try:
        run(data_folder(), sys.stdout.buffer)
    except BrokenPipeError:
        # Python writes once more at its end, which must not fail either.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
