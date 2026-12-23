"""iCalendar files (RFC 5545): reading, repeat rules, and changes that leave everything else as it was."""
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from itertools import chain
import re
import model

PARAMETERS = re.compile(r';([A-Za-z0-9-]+)=((?:"[^"]*"|[^";:,]*)(?:,(?:"[^"]*"|[^";:,]*))*)')
DURATION = re.compile(r"([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?")
WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
FREQUENCIES = {"day": "DAILY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}
PLACES = {"title": "SUMMARY", "location": "LOCATION", "notes": "DESCRIPTION"}
# Other forms of the same text, which would contradict the new one.
FORMS = {"location": ("GEO", "X-APPLE-STRUCTURED-LOCATION"), "notes": ("X-ALT-DESC",)}
POPUPS = ("DISPLAY", "AUDIO")
REPEATING = ("RRULE", "RDATE", "EXDATE", "EXRULE")
# Without one of these lines an event would be shown at a wrong time.
NEEDED = (*REPEATING, "RECURRENCE-ID", "DTSTART", "DTEND", "DURATION", "STATUS", "BEGIN", "END")
SECOND, MINUTE, DAY = timedelta(seconds=1), timedelta(minutes=1), timedelta(days=1)
# A small file with a rule for every second would fill the memory.
TIMES_A_DAY = 24
ZONE_RULES = 40
PRODUCT = "-//Quickshell Calendar//EN"


class Unknown(ValueError):
    """A repeat rule that this app does not know."""


# Files, components and lines

class Line:
    """One content line. Its text stays as it came until it is replaced as a whole.

    A line with a mistake has no name. It is kept, and otherwise ignored unless the times depend on it.
    """

    def __init__(self, text):
        self.text, self.name, self.head, self.value, self.parameters = text, "", "", "", {}
        name = re.match(r"[A-Za-z0-9-]+", text)
        if not name:
            return
        parameters, position = {}, name.end()
        while found := PARAMETERS.match(text, position):
            parameters[found[1].upper()] = found[2].replace('"', "")
            position = found.end()
        if text[position:position + 1] == ":":
            self.name, self.parameters = name[0].upper(), parameters
            self.head, self.value = text[name.end():position], text[position + 1:]
        elif name[0].upper() in NEEDED:
            raise ValueError("a line with a mistake")


class Component:
    def __init__(self, name, lines=(), parts=()):
        self.name, self.lines, self.parts = name, list(lines), list(parts)

    def copy(self):
        return Component(self.name, self.lines, [part.copy() for part in self.parts])

    def all(self, name):
        return [line for line in self.lines if line.name == name]

    def broken(self, name):
        """How many lines with this name have a mistake."""
        return sum(not line.name and line.text.upper().startswith(name) for line in self.lines)

    def line(self, name):
        return next(iter(self.all(name)), None)

    def value(self, name, default=""):
        line = self.line(name)
        return line.value if line else default

    def text(self, name):
        return unescape(self.value(name))

    def remove(self, *names):
        self.lines = [line for line in self.lines if line.name not in names]

    def put(self, name, value, head=""):
        """Replace the lines of this name by one, at the place of the first."""
        new = Line(f"{name}{head}:{value}")
        place = next((place for place, line in enumerate(self.lines) if line.name == name), len(self.lines))
        self.remove(name)
        self.lines.insert(place, new)

    def put_more(self, name, value, head=""):
        """Add a line after those of the same name."""
        places = [place for place, line in enumerate(self.lines) if line.name == name]
        self.lines.insert(places[-1] + 1 if places else len(self.lines), Line(f"{name}{head}:{value}"))

    def children(self, name):
        return [part for part in self.parts if part.name == name]

    def output(self):
        yield f"BEGIN:{self.name}"
        for line in self.lines:
            yield line.text
        for part in self.parts:
            yield from part.output()
        yield f"END:{self.name}"


def read(data):
    """The VCALENDAR of a file. Lines are joined before decoding, because a break may be inside a character."""
    text = re.sub(rb"\n[ \t]", b"", data.replace(b"\r\n", b"\n")).decode("utf-8-sig")
    top = Component("")
    path = [top]
    for each in text.split("\n"):
        if not each.strip():
            continue
        line = Line(each)
        if line.name == "BEGIN":
            part = Component(line.value.strip().upper())
            path[-1].parts.append(part)
            path.append(part)
        elif line.name == "END":
            if len(path) == 1 or path.pop().name != line.value.strip().upper():
                raise ValueError("wrong end")
        elif len(path) == 1:
            raise ValueError("a line outside")
        else:
            path[-1].lines.append(line)
    if len(path) != 1 or [part.name for part in top.parts] != ["VCALENDAR"]:
        raise ValueError("not one calendar")
    return top.parts[0]


def write(calendar):
    """The file as bytes, with lines of at most 75 bytes."""
    result = []
    for text in calendar.output():
        rest = text.encode()
        limit = 75
        while len(rest) > limit:
            end = limit
            while rest[end] & 0xC0 == 0x80:
                end -= 1
            result.append(rest[:end])
            rest = b" " + rest[end:]
        result.append(rest)
    return b"\r\n".join(result) + b"\r\n"


def unescape(text):
    return re.sub(r"\\(.)", lambda found: "\n" if found[1] in "nN" else found[1], text)


def escape(text):
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text.replace("\r\n", "\n").replace("\r", "\n"))
    return re.sub(r"[\\;,]", r"\\\g<0>", text).replace("\n", "\\n")


# Times and zones

class When:
    """A date, or a wall time in a zone. `head` is what the line has between its name and the value."""

    def __init__(self, wall, zone, name, head):
        self.wall, self.zone, self.name, self.head = wall, zone, name, head

    @property
    def all_day(self):
        return self.zone is None

    def instant(self):
        return self.wall.replace(tzinfo=self.zone).astimezone(timezone.utc)

    def at(self, wall):
        return When(wall, self.zone, self.name, self.head)

    def key(self):
        """What identifies a date of a series, whatever zone it is written in."""
        return f"{self.wall:%Y%m%d}" if self.all_day else f"{self.instant():%Y%m%dT%H%M%SZ}"

    def value(self):
        return f"{self.wall:%Y%m%d}" if self.all_day else f"{self.wall:%Y%m%dT%H%M%S}" + "Z" * (self.zone is timezone.utc)

    def stored(self):
        return self.wall.date().isoformat() if self.all_day else model.utc_text(self.instant())


class Zones:
    """The time zones a file names."""

    def __init__(self, calendar):
        self.calendar = calendar
        self.known = {}

    def find(self, name):
        if name not in self.known:
            self.known[name] = self._find(name)
        return self.known[name]

    def _find(self, name):
        if name is None:
            # A time without a zone means the wall clock wherever the user is.
            name = model.local_zone()
            return model.zone_info(name), name
        parts = name.strip("/").split("/")
        # Some programs put their own name in front, as in /freeassociation.sourceforge.net/Europe/Berlin.
        for known in (name, *("/".join(parts[-count:]) for count in (3, 2))):
            if model.is_zone(known):
                return model.zone_info(known), known
        for part in self.calendar.children("VTIMEZONE"):
            if part.value("TZID") == name:
                place = part.value("X-LIC-LOCATION")
                return (model.zone_info(place), place) if model.is_zone(place) else (OwnZone(part), name)
        raise ValueError("unknown time zone")

    def times(self, line):
        """Every time in a line."""
        return [self.time(value, line) for value in line.value.split(",")]

    def time(self, value, line):
        # A period starts with its start.
        value = value.strip().split("/")[0]
        if re.fullmatch(r"\d{8}", value):
            return When(datetime.strptime(value, "%Y%m%d"), None, None, ";VALUE=DATE")
        wall = datetime.strptime(value.removesuffix("Z"), "%Y%m%dT%H%M%S")
        if value.endswith("Z"):
            return When(wall, timezone.utc, "UTC", "")
        name = line.parameters.get("TZID")
        zone, known = self.find(name)
        return When(wall, zone, known, f';TZID={_quoted(name)}' if name else "")


class OwnZone(tzinfo):
    """A zone that only the file itself describes."""

    def __init__(self, component):
        self.changes = []
        for part in component.parts:
            start = datetime.strptime(part.value("DTSTART")[:15], "%Y%m%dT%H%M%S")
            more = [datetime.strptime(each[:15], "%Y%m%dT%H%M%S") for line in part.all("RDATE") for each in line.value.split(",")]
            rules = [Rule(line.value, start, timezone(_offset(part.value("TZOFFSETFROM")))) for line in part.all("RRULE")]
            self.changes.append((start, more, rules, _offset(part.value("TZOFFSETFROM")), _offset(part.value("TZOFFSETTO"))))
        rules = [rule for change in self.changes for rule in change[2]]
        if not self.changes or len(rules) > ZONE_RULES or any(rule.every != "YEARLY" or len(rule.months) != 1 or len(rule.clocks) > 1 for rule in rules):
            raise ValueError("not a time zone")
        self.years = {}

    def utcoffset(self, moment):
        wall = moment.replace(tzinfo=None)
        return self._last(wall.year, lambda change: change[0] <= wall)

    def fromutc(self, moment):
        now = moment.replace(tzinfo=None)
        return moment + self._last(now.year, lambda change: change[0] <= now + change[1])

    def _last(self, year, happened):
        """The offset after the last change that has happened, or the one before all changes."""
        before = [change for change in self._around(year) if happened(change)]
        return max(before)[2] if before else min(self.changes, key=lambda change: change[0])[3]

    def _around(self, year):
        """The changes from the last one before a year to its end, as wall times of the offset before."""
        if year not in self.years:
            first, end = datetime(max(year - 1, 1), 1, 1), datetime(min(year + 1, 9999), 1, 2)
            found = []
            for start, more, rules, old, new in self.changes:
                between = lambda low, high: (wall for wall in chain((start, *more), *(rule.walls(low, high) for rule in rules))
                                             if low <= wall <= high)
                # Going back in steps, because the last change is mostly near, but a zone can start in the year 1.
                earlier = (max(between(datetime(max(year - back, 1), 1, 1), first), default=None) for back in (10, 100, 9999))
                walls = list(between(first, end)) or [next(filter(None, earlier), None)]
                found += [(wall, old, new) for wall in walls if wall]
            self.years[year] = found
        return self.years[year]

    def dst(self, _):
        return None

    def tzname(self, _):
        return None


def _offset(text):
    sign, hours, minutes, seconds = re.fullmatch(r"([+-])(\d\d)(\d\d)(\d\d)?", text).groups()
    size = timedelta(hours=int(hours), minutes=int(minutes), seconds=int(seconds or 0))
    return -size if sign == "-" else size


def _quoted(value):
    return f'"{value}"' if re.search("[;:,]", value) else value


def zone_component(name, year):
    """A VTIMEZONE with the rules of a known zone from a year on."""
    zone = model.zone_info(name)
    # From the year before, so that the first months have a change that they follow.
    years = 12
    changes = _changes(zone, year - 1, years)
    offset = datetime(year - 1, 1, 1, tzinfo=zone).utcoffset()
    parts = [Component("STANDARD", [Line("DTSTART:19700101T000000"), Line(f"TZOFFSETFROM:{_offset_text(offset)}"),
                                    Line(f"TZOFFSETTO:{_offset_text(offset)}")])]
    yearly = [_yearly([each for each in changes if each[2] > each[1]]), _yearly([each for each in changes if each[2] < each[1]])]
    if changes and all(yearly) and len(changes) == 2 * years:
        parts = [_zone_part(change, Line(f"RRULE:FREQ=YEARLY;{rule}")) for change, rule in yearly]
    else:
        # Changes without a pattern are listed one by one.
        parts += [_zone_part(change) for change in changes]
    return Component("VTIMEZONE", [Line(f"TZID:{name}")], parts)


def _changes(zone, year, years):
    """The clock changes from a year on: the wall time before, and both offsets."""
    found = []
    moment, end = datetime(year, 1, 1, tzinfo=timezone.utc), datetime(year + years, 1, 1, tzinfo=timezone.utc)
    offset = lambda at: at.astimezone(zone).utcoffset()
    while moment < end:
        if offset(moment) != offset(moment + DAY):
            first, last = moment, moment + DAY
            while last - first > SECOND:
                middle = first + (last - first) // 2
                middle = middle.replace(microsecond=0)
                if offset(middle) == offset(first):
                    first = middle
                else:
                    last = middle
            old, new = offset(first), offset(last)
            found.append(((last + old).replace(tzinfo=None), old, new))
        moment += DAY
    return found


def _yearly(changes):
    """The first change with the yearly rule that all of them follow, or None."""
    if not changes:
        return None
    for rule in (lambda day: (day.day - 1) // 7 + 1, lambda day: -((_month_days(day.year, day.month) - day.day) // 7 + 1)):
        forms = {(wall.month, rule(wall), wall.weekday(), wall.time(), old, new) for wall, old, new in changes}
        if len(forms) == 1:
            month, count, weekday, *_ = forms.pop()
            return changes[0], f"BYMONTH={month};BYDAY={count}{WEEKDAYS[weekday]}"
    return None


def _zone_part(change, *more):
    wall, old, new = change
    return Component("DAYLIGHT" if new > old else "STANDARD", [
        Line(f"DTSTART:{wall:%Y%m%dT%H%M%S}"), Line(f"TZOFFSETFROM:{_offset_text(old)}"), Line(f"TZOFFSETTO:{_offset_text(new)}"), *more])


def _offset_text(offset):
    minutes = round(offset.total_seconds() / 60)
    return f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02}{abs(minutes) % 60:02}"


def duration(text):
    """The days, which follow the wall clock, and the exact time in addition."""
    found = DURATION.fullmatch(text.strip())
    if not found or not any(found.groups()[1:]):
        raise ValueError("not a duration")
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in found.groups()[1:])
    sign = -1 if found[1] == "-" else 1
    return sign * (7 * weeks + days) * DAY, sign * timedelta(hours=hours, minutes=minutes, seconds=seconds)


# Repeat rules

def _month_days(year, month):
    return (date(year + month // 12, month % 12 + 1, 1) - date(year, month, 1)).days if (year, month) != (9999, 12) else 31


class Rule:
    """The dates of an RRULE as wall times. The start always counts as the first date."""

    KNOWN = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "WKST", "BYMONTH", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO", "BYDAY",
             "BYSETPOS", "BYHOUR", "BYMINUTE", "BYSECOND"}

    def __init__(self, text, start, zone):
        try:
            parts = dict(part.split("=") for part in text.upper().strip().rstrip(";").split(";"))
            if not set(parts) <= self.KNOWN or parts["FREQ"] not in FREQUENCIES.values():
                raise Unknown("unknown rule")
            self._read(parts, start, zone)
        except (KeyError, ValueError, TypeError) as error:
            raise Unknown("unknown rule") from error

    def _read(self, parts, start, zone):
        numbers = lambda name, low, high: [_between(int(each), low, high) for each in parts[name].split(",")] if name in parts else []
        self.start, self.every = start, parts["FREQ"]
        self.step = _between(int(parts.get("INTERVAL", 1)), 1, 100_000)
        self.count = _between(int(parts["COUNT"]), 1, 10_000_000) if "COUNT" in parts else None
        self.until = _until(parts["UNTIL"], zone) if "UNTIL" in parts else None
        self.first_weekday = WEEKDAYS.index(parts.get("WKST", "MO"))
        self.months, self.month_days = numbers("BYMONTH", 1, 12), numbers("BYMONTHDAY", -31, 31)
        self.year_days, self.weeks = numbers("BYYEARDAY", -366, 366), numbers("BYWEEKNO", -53, 53)
        self.places = numbers("BYSETPOS", -366, 366)
        self.weekdays = []
        for each in parts["BYDAY"].split(",") if "BYDAY" in parts else []:
            count, name = re.fullmatch(r"([+-]?\d+)?([A-Z]{2})", each).groups()
            self.weekdays.append((int(count or 0), WEEKDAYS.index(name)))
        if any(count for count, _ in self.weekdays) and self.every not in ("MONTHLY", "YEARLY") \
                or self.weeks and self.every != "YEARLY":
            raise Unknown("unknown rule")
        clocks = {(hour, minute, second) for hour in numbers("BYHOUR", 0, 23) or [start.hour]
                  for minute in numbers("BYMINUTE", 0, 59) or [start.minute] for second in numbers("BYSECOND", 0, 59) or [start.second]}
        if len(clocks) > TIMES_A_DAY:
            raise Unknown("too many dates")
        self.clocks = sorted(time(*each) for each in clocks)
        self.own_clock = any(name in parts for name in ("BYHOUR", "BYMINUTE", "BYSECOND"))
        if not (self.weekdays or self.month_days or self.year_days):
            # What the rule leaves open comes from the start.
            if self.every == "WEEKLY" or self.weeks:
                self.weekdays = [(0, start.weekday())]
            elif self.every in ("MONTHLY", "YEARLY"):
                self.month_days = [start.day]
                if self.every == "YEARLY":
                    self.months = self.months or [start.month]

    def walls(self, first, end):
        """The dates from `first` to `end`, both included."""
        if self.until is not None:
            end = min(end, self.until)
        number = 1
        if first <= self.start <= end:
            yield self.start
        for days in self._periods(first, end):
            walls = [datetime.combine(day, clock) for day in days if self._fits(day) for clock in self.clocks]
            if self.places:
                walls = [walls[place] for place in sorted({place - 1 if place > 0 else len(walls) + place for place in self.places})
                         if 0 <= place < len(walls)]
            for wall in walls:
                if wall <= self.start:
                    continue
                number += 1
                if wall > end or self.count and number > self.count:
                    return
                if wall >= first:
                    yield wall

    def _periods(self, first, end):
        """The days of each period: a day, a week, a month or a year. Without a count, those before `first` are skipped."""
        start, last = self.start.date(), end.date()
        near = start if self.count else max(start, first.date())
        if self.every == "DAILY":
            step, origin = self.step, start
        else:
            step, origin = 7 * self.step, start - ((start.weekday() - self.first_weekday) % 7) * DAY
        if self.every in ("DAILY", "WEEKLY"):
            size = 1 if self.every == "DAILY" else 7
            number = (near - origin).days // step
            while (position := origin.toordinal() + number * step) <= last.toordinal():
                yield [date.fromordinal(each) for each in range(position, position + size) if each <= date.max.toordinal()]
                number += 1
            return
        size = 1 if self.every == "MONTHLY" else 12
        origin = (start.year * 12 + start.month - 1) // size * size
        number = (near.year * 12 + near.month - 1 - origin) // (size * self.step)
        while (month := origin + number * size * self.step) <= last.year * 12 + last.month - 1:
            opening = date(month // 12, month % 12 + 1, 1)
            count = sum(_month_days((month + each) // 12, (month + each) % 12 + 1) for each in range(size))
            yield [date.fromordinal(opening.toordinal() + each) for each in range(count)]
            number += 1

    def _fits(self, day):
        if self.months and day.month not in self.months:
            return False
        length = _month_days(day.year, day.month)
        if self.month_days and not {day.day, day.day - length - 1} & set(self.month_days):
            return False
        year = date(day.year, 12, 31).timetuple().tm_yday
        number = day.timetuple().tm_yday
        if self.year_days and not {number, number - year - 1} & set(self.year_days):
            return False
        if self.weeks and not self._week(day) & set(self.weeks):
            return False
        if not self.weekdays:
            return True
        # A counted weekday counts in the month, or in the year when the rule names no month.
        if self.every == "MONTHLY" or self.months:
            counts = 0, (day.day - 1) // 7 + 1, -((length - day.day) // 7 + 1)
        else:
            counts = 0, (number - 1) // 7 + 1, -((year - number) // 7 + 1)
        return any((count, day.weekday()) in self.weekdays for count in counts)

    def _week(self, day):
        """The number of the day's week, counted from both ends of the year that the week belongs to."""
        opening = day - ((day.weekday() - self.first_weekday) % 7) * DAY
        year = (opening + 3 * DAY).year
        first, following = (self._first_week(each) for each in (year, year + 1))
        number = (opening - first).days // 7 + 1
        return {number, number - (following - first).days // 7 - 1}

    def _first_week(self, year):
        """The first day of the first week that has at least four days in the year."""
        fourth = date(year, 1, 4)
        return fourth - ((fourth.weekday() - self.first_weekday) % 7) * DAY


def _between(number, low, high):
    if not low <= number <= high or number == 0 and low < 0:
        raise Unknown("unknown rule")
    return number


def _until(text, zone):
    """The last wall time of a rule. A date includes its whole day."""
    if len(text) == 8:
        return datetime.combine(datetime.strptime(text, "%Y%m%d"), time(23, 59, 59))
    wall = datetime.strptime(text.removesuffix("Z"), "%Y%m%dT%H%M%S")
    # Some programs write the last day of the year 9999 for a series without an end.
    if text.endswith("Z") and zone is not None and wall.year < 9999:
        return wall.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None, fold=0)
    return wall


def rule(wanted):
    """The repeat rule of a new event. A timed one needs its limit as the last instant of the last day."""
    text, until = f"RRULE:FREQ={FREQUENCIES[wanted['repeat']['every']]}", wanted["repeat"]["until"]
    if until is None:
        return text
    if wanted["all_day"]:
        return f"{text};UNTIL={until.replace('-', '')}"
    following = (date.fromisoformat(until) + DAY).isoformat()
    return f"{text};UNTIL={model.instant(model.day_start(following, wanted['zone'])) - SECOND:%Y%m%dT%H%M%SZ}"


# Entries: one file holds one event, or a series with its changed dates

class Date:
    """One date of an entry. `key` is None for an event that does not repeat."""

    def __init__(self, key, component, start, end):
        self.key, self.component, self.start, self.end = key, component, start, end


class Entry:
    def __init__(self, data):
        self.calendar = read(data)
        self.zones = Zones(self.calendar)
        self.master, self.changed = None, {}
        for part in self.calendar.children("VEVENT"):
            line = part.line("RECURRENCE-ID")
            if line:
                self.changed[self.zones.times(line)[0].key()] = part
            elif self.master:
                raise ValueError("two events in one file")
            else:
                self.master = part
        if not self.master and not self.changed:
            raise ValueError("no event")

    @property
    def uid(self):
        return (self.master or next(iter(self.changed.values()))).value("UID")

    @property
    def repeats(self):
        return bool(self.master) and any(self.master.line(name) for name in ("RRULE", "RDATE"))

    @property
    def known(self):
        """Whether every date can be worked out."""
        try:
            self._rules()
            return True
        except Unknown:
            return False

    def _rules(self):
        start = self.zones.times(self.master.line("DTSTART"))[0]
        if self.master.line("EXRULE") \
                or any(line.parameters.get("VALUE", "").upper() == "PERIOD" for line in self.master.all("RDATE")) \
                or any("RANGE" in part.line("RECURRENCE-ID").parameters for part in self.changed.values()):
            raise Unknown("unknown rule")
        rules = [Rule(line.value, start.wall, start.zone) for line in self.master.all("RRULE")]
        if sum(len(each.clocks) for each in rules) > TIMES_A_DAY:
            raise Unknown("too many dates")
        return start, rules

    def span(self, component):
        """The start and the end of an event."""
        start = self.zones.times(component.line("DTSTART"))[0]
        if line := component.line("DTEND"):
            end = self.zones.times(line)[0]
            if end.all_day != start.all_day:
                raise ValueError("a date and a time")
        elif line := component.line("DURATION"):
            days, exact = duration(line.value)
            end = self._later(start.at(start.wall + days), exact)
        else:
            end = start.at(start.wall + DAY * start.all_day)
        return start, end

    @staticmethod
    def _later(when, size):
        if when.all_day:
            return when.at(when.wall + size)
        return when.at((when.instant() + size).astimezone(when.zone).replace(tzinfo=None))

    def dates(self, first, end):
        """The dates that may touch the instants from `first` to `end`. Those that were called off are left out."""
        found = [self._changed(key) for key in self.changed]
        if self.master and not self.repeats:
            found.append(Date(None, self.master, *self.span(self.master)))
        elif self.master:
            found += self._dates(first, end)
        return [each for each in found if each.component.value("STATUS").upper() != "CANCELLED"]

    def _changed(self, key):
        return Date(key, self.changed[key], *self.span(self.changed[key]))

    def _dates(self, first, end):
        start, last = self.span(self.master)
        try:
            _, rules = self._rules()
        except Unknown:
            return [Date(start.key(), self.master, start, last)] if start.key() not in self.changed else []
        size = last.wall - start.wall if start.all_day else last.instant() - start.instant()
        # Two days more on each side cover every zone.
        first, end = (moment.replace(tzinfo=None) for moment in (first - size - 2 * DAY, end + 2 * DAY))
        walls = {start.wall} | {wall for rule in rules for wall in rule.walls(first, end)}
        found = {start.at(wall).key(): start.at(wall) for wall in walls}
        found |= {each.key(): each for line in self.master.all("RDATE") for each in self.zones.times(line)
                  if each.all_day == start.all_day}
        for each in (each for line in self.master.all("EXDATE") for each in self.zones.times(line)):
            found.pop(each.key(), None)
            if each.all_day and not start.all_day:
                found = {key: when for key, when in found.items() if when.wall.date() != each.wall.date()}
        return [Date(key, self.master, when, self._later(when, size)) for key, when in found.items() if key not in self.changed]

    def date(self, key):
        """One date by its key, or None when it was deleted."""
        if key in self.changed:
            found = self._changed(key)
            return None if found.component.value("STATUS").upper() == "CANCELLED" else found
        if not self.repeats:
            return None
        moment = datetime.strptime(key.removesuffix("Z"), "%Y%m%d" if len(key) == 8 else "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        return next((each for each in self.dates(moment - DAY, moment + DAY) if each.key == key), None)

    # Changes

    def change(self, key, wanted):
        """Write the wanted fields to the event, or to one date of the series."""
        component = self.master if key is None else self.changed.get(key) or self._own_date(key)
        self._write(component, wanted)

    def _own_date(self, key):
        """Give one date of a series an event of its own, which starts as a copy."""
        found = self.date(key)
        if found is None:
            raise ValueError("no such date")
        own = found.component.copy()
        own.remove(*REPEATING, "DURATION", "DTEND")
        own.put("RECURRENCE-ID", found.start.value(), found.start.head)
        own.put("DTSTART", found.start.value(), found.start.head)
        self._put_time(own, "DTEND", found.end)
        self.calendar.parts.append(own)
        self.changed[key] = own
        return own

    def change_series(self, wanted):
        """Write the wanted fields to a series. What single dates have of their own stays."""
        before = self.master.copy()
        start, end = self.span(self.master)
        if "starts" in wanted:
            if start.all_day or wanted["all_day"]:
                raise ValueError("an all-day series keeps its dates")
            self._move(start, end, wanted)
        self._write(self.master, {name: value for name, value in wanted.items() if name not in model.TIMES})
        for own in self.changed.values():
            same = {name: wanted[name] for name in PLACES if name in wanted and own.text(PLACES[name]) == before.text(PLACES[name])}
            if "reminders" in wanted and reminders(own, *self.span(own)) == reminders(before, start, end):
                same["reminders"] = wanted["reminders"]
            if same:
                self._write(own, same)

    def _move(self, start, end, wanted):
        """Move every date by the same wall-clock time, also those that identify changed and deleted ones."""
        _, rules = self._rules()
        if any(rule.own_clock for rule in rules):
            raise ValueError("the rule has a time of its own")
        zone = start.zone
        local = lambda moment: moment.astimezone(zone).replace(tzinfo=None)
        new_start, new_end = (local(model.instant(wanted[name])) for name in ("starts", "ends"))
        by, end_by = new_start - start.wall, new_end - local(end.instant())
        moved = lambda when: start.at(local(when.instant()) + by)
        for own in self.changed.values():
            line = own.line("RECURRENCE-ID")
            slot = self.zones.times(line)[0]
            own_start, own_end = self.span(own)
            if not slot.all_day:
                if not own_start.all_day and own_start.key() == slot.key():
                    self._put_time(own, "DTSTART", moved(own_start))
                    own.remove("DURATION")
                    self._put_time(own, "DTEND", start.at(local(own_end.instant()) + end_by))
                own.put("RECURRENCE-ID", moved(slot).value(), start.head)
        for name in ("RDATE", "EXDATE"):
            times = [when for line in self.master.all(name) for when in self.zones.times(line)]
            days = [line for line in self.master.all(name) if line.parameters.get("VALUE", "").upper() == "DATE"]
            if times:
                self.master.remove(name)
                self.master.lines += days
                if values := [moved(when).value() for when in times if not when.all_day]:
                    self.master.put_more(name, ",".join(values), start.head)
        for place, line in enumerate(self.master.lines):
            if line.name == "RRULE" and (until := re.search(r"UNTIL=(\d{8})(?=;|\s*$)", line.value, re.IGNORECASE)):
                limit = datetime.strptime(until[1], "%Y%m%d")
                if limit.year == 9999:
                    continue
                limit += new_start.date() - start.wall.date()
                self.master.lines[place] = Line(line.text.replace(until[0], f"UNTIL={limit:%Y%m%d}"))
            elif line.name == "RRULE" and (until := re.search(r"UNTIL=(\d{8}T\d{6})(Z?)", line.value, re.IGNORECASE)):
                limit = datetime.strptime(until[1], "%Y%m%dT%H%M%S")
                if limit.year == 9999:
                    continue
                limit = limit.replace(tzinfo=timezone.utc) if until[2] else limit.replace(tzinfo=zone)
                wall = local(limit) + by
                # Only a start without a zone has a limit without one.
                text = start.at(wall).value() if not start.head else f"{start.at(wall).instant():%Y%m%dT%H%M%SZ}"
                self.master.lines[place] = Line(line.text.replace(until[0], f"UNTIL={text}"))
        self.master.remove("DURATION")
        self._put_time(self.master, "DTSTART", start.at(new_start))
        self._put_time(self.master, "DTEND", start.at(new_end))

    def _write(self, component, wanted):
        if "starts" in wanted:
            component.remove("DURATION")
            for name, line in (("starts", "DTSTART"), ("ends", "DTEND")):
                self._put_time(component, line, self._when(wanted, name))
        for name, line in PLACES.items():
            if name in wanted:
                component.remove(*FORMS.get(name, ()))
                if wanted[name]:
                    component.put(line, escape(wanted[name]))
                else:
                    component.remove(line)
        if "reminders" in wanted:
            title = component.value("SUMMARY") or "Reminder"
            component.parts = [part for part in component.parts if not _is_popup(part)] + [
                Component("VALARM", [Line("ACTION:DISPLAY"), Line(f"DESCRIPTION:{title}"),
                                     Line(f"TRIGGER:{'-' if minutes > 0 else ''}PT{abs(minutes)}M")])
                for minutes in wanted["reminders"] or []]
        if set(wanted) != {"reminders"}:
            sequence = component.value("SEQUENCE", "0")
            component.put("SEQUENCE", int(sequence) + 1 if sequence.isdecimal() else 1)
        for name in ("DTSTAMP", "LAST-MODIFIED"):
            component.put(name, f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}")

    def _when(self, wanted, name):
        if wanted["all_day"]:
            return When(datetime.fromisoformat(wanted[name]), None, None, ";VALUE=DATE")
        moment = model.instant(wanted[name])
        zone = model.zone_info(wanted["zone"])
        wall = moment.astimezone(zone)
        if wanted["zone"] == "UTC" or wall.fold:
            # A wall time in the hour that repeats in autumn would mean the first of two instants.
            return When(moment.astimezone(timezone.utc).replace(tzinfo=None), timezone.utc, "UTC", "")
        return When(wall.replace(tzinfo=None), zone, wanted["zone"], f";TZID={_quoted(wanted['zone'])}")

    def _put_time(self, component, name, when):
        component.put(name, when.value(), when.head)
        zone = component.line(name).parameters.get("TZID")
        if zone and model.is_zone(zone) and not any(part.value("TZID") == zone for part in self.calendar.children("VTIMEZONE")):
            self.calendar.parts.insert(0, zone_component(zone, when.wall.year))

    def delete_date(self, key):
        """Take one date out. Return whether anything is left."""
        found = self.date(key)
        if found is None:
            raise ValueError("no such date")
        own = self.changed.pop(key, None)
        if own:
            slot = self.zones.times(own.line("RECURRENCE-ID"))[0]
            self.calendar.parts.remove(own)
        else:
            slot = found.start
        if self.master:
            start = self.zones.times(self.master.line("DTSTART"))[0]
            if not slot.all_day and not start.all_day:
                slot = start.at(slot.instant().astimezone(start.zone).replace(tzinfo=None))
            self.master.put_more("EXDATE", slot.value(), slot.head)
            self._write(self.master, {})
        return bool(self.master or self.changed)


def new_entry(uid, wanted):
    """The file of a new event."""
    event = Component("VEVENT", [Line(f"UID:{uid}"), Line(f"CREATED:{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"),
                                 Line("DTSTART:19700101T000000Z"), Line("DTEND:19700101T000000Z")])
    calendar = Component("VCALENDAR", [Line("VERSION:2.0"), Line(f"PRODID:{PRODUCT}"), Line("CALSCALE:GREGORIAN")], [event])
    entry = Entry(write(calendar))
    entry.change(None, {name: value for name, value in wanted.items() if name != "repeat"})
    entry.master.put("SEQUENCE", "0")
    if wanted["repeat"]:
        entry.master.lines.append(Line(rule(wanted)))
    return entry


# Reminders

def _is_popup(part):
    return part.name == "VALARM" and part.value("ACTION").strip().upper() in POPUPS


def reminders(component, start, end):
    """The minutes before the start of every reminder that pops up."""
    found = set()
    for part in component.parts:
        if not _is_popup(part) or not (line := part.line("TRIGGER")):
            continue
        begins = start.wall.replace(tzinfo=start.zone or model.zone_info(model.local_zone()))
        if line.parameters.get("VALUE", "").upper() == "DATE-TIME":
            before = begins - datetime.strptime(line.value.strip(), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        else:
            before = -sum(duration(line.value), timedelta())
            if line.parameters.get("RELATED", "").upper() == "END":
                before -= end.wall - start.wall if start.all_day else end.instant() - start.instant()
        found.add(round(before / MINUTE))
    return sorted(found)
