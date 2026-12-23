from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_caldav import ics
import ical
import model

ZONE = "Europe/Zurich"
OWN_ZONE = """BEGIN:VTIMEZONE TZID:Office BEGIN:DAYLIGHT DTSTART:19700329T020000 TZOFFSETFROM:+0100 TZOFFSETTO:+0200
    RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU END:DAYLIGHT BEGIN:STANDARD DTSTART:19701025T030000 TZOFFSETFROM:+0200 TZOFFSETTO:+0100
    RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU END:STANDARD END:VTIMEZONE"""
WEEKLY = ("UID:w", f"DTSTART;TZID={ZONE}:20260302T090000", f"DTEND;TZID={ZONE}:20260302T100000", "RRULE:FREQ=WEEKLY", "SUMMARY:Standup")
MARCH = datetime(2026, 3, 1, tzinfo=timezone.utc), datetime(2026, 4, 10, tzinfo=timezone.utc)


def entry(*lines, zone=""):
    return ical.Entry(ics(*lines, zone=zone).encode())


def dates(found, first=MARCH[0], end=MARCH[1]):
    """The starts between two instants. An entry may also give dates near them."""
    starts = sorted(each.start.stored() for each in found.dates(first, end))
    return [each for each in starts if model.utc_text(first) <= each < model.utc_text(end)]


def reread(found):
    return ical.Entry(ical.write(found.calendar))


class IcalCase(unittest.TestCase):
    def setUp(self):
        zone = patch.dict(os.environ, TZ=ZONE)
        zone.start()
        self.addCleanup(zone.stop)


class FileTest(IcalCase):
    def test_an_unchanged_file_stays_the_same(self):
        text = ics("UID:1", "DTSTART:20260302T080000Z", 'ATTENDEE;CN="B; C:D";ROLE=CHAIR:mailto:b@example.com', "X-OWN;A=1:x\\;y",
                   "BEGIN:VALARM", "ACTION:EMAIL", "TRIGGER:-PT5M", "END:VALARM")
        self.assertEqual(ical.write(ical.read(text.encode())), text.encode())

    def test_long_lines_are_joined_and_split_between_characters(self):
        found = entry("UID:1", "DTSTART:20260302T080000Z", "SUMMARY:x")
        found.change(None, {"title": "ü€😀" * 60})
        data = ical.write(found.calendar)
        self.assertLessEqual(max(map(len, data.split(b"\r\n"))), 75)
        for line in data.split(b"\r\n"):
            line.decode()
        self.assertEqual(ical.Entry(data).master.text("SUMMARY"), "ü€😀" * 60)
        # Some programs break a line inside a character.
        self.assertEqual(ical.Entry(ics("UID:1", "SUMMARY:ü").encode().replace(b"\xc3\xbc", b"\xc3\r\n \xbc")).master.text("SUMMARY"), "ü")

    def test_texts(self):
        for text in ("a\\nb", "a\nb", "1,2;3\\", "x: \"y\""):
            self.assertEqual(ical.unescape(ical.escape(text)), text)
        self.assertEqual(ical.escape("a\r\nb\x07"), "a\\nb")

    def test_broken_files(self):
        for text in ("", "BEGIN:VCALENDAR", "BEGIN:VCALENDAR\nEND:VEVENT", "SUMMARY:x", "BEGIN:VCALENDAR\nEND:VCALENDAR"):
            with self.subTest(text), self.assertRaises(ValueError):
                ical.Entry(text.encode())


    def test_a_line_with_a_mistake_is_kept_and_ignored(self):
        text = ics("UID:1", "DTSTART:20260302T080000Z", "X_ODD:1", "no line", "SUMMARY;x:y", "SUMMARY:Lunch")
        found = ical.Entry(text.encode())
        self.assertEqual((found.master.text("SUMMARY"), ical.write(found.calendar)), ("Lunch", text.encode()))
        for line in ("RRULE;FREQ=DAILY", 'EXDATE;TZID="x:20260302T080000', "RECURRENCE-ID"):
            with self.assertRaises(ValueError):
                ical.Entry(ics("UID:1", "DTSTART:20260302T080000Z", line).encode())


class TimeTest(IcalCase):
    def span(self, *lines, zone=""):
        found = entry("UID:1", *lines, zone=zone)
        return tuple(each.stored() for each in found.span(found.master))

    def test_kinds_of_times(self):
        for lines, wanted in (
                (["DTSTART:20260302T080000Z", "DTEND:20260302T090000Z"], ("2026-03-02T08:00:00Z", "2026-03-02T09:00:00Z")),
                (["DTSTART;TZID=Europe/Berlin:20260702T080000", "DURATION:PT1H30M"], ("2026-07-02T06:00:00Z", "2026-07-02T07:30:00Z")),
                (["DTSTART;TZID=W. Europe Standard Time:20260302T080000"], ("2026-03-02T07:00:00Z", "2026-03-02T07:00:00Z")),
                (["DTSTART;TZID=/freeassociation.sourceforge.net/Europe/Berlin:20260302T080000"], ("2026-03-02T07:00:00Z",) * 2),
                (["DTSTART:20260302T080000"], ("2026-03-02T07:00:00Z",) * 2),
                (["DTSTART;VALUE=DATE:20260302"], ("2026-03-02", "2026-03-03")),
                (["DTSTART;VALUE=DATE:20260302", "DURATION:P2D"], ("2026-03-02", "2026-03-04")),
                # A day over the change of the clocks has 23 hours.
                (["DTSTART;TZID=Europe/Berlin:20260328T120000", "DURATION:P1D"], ("2026-03-28T11:00:00Z", "2026-03-29T10:00:00Z")),
                (["DTSTART;TZID=Europe/Berlin:20260328T120000", "DURATION:PT24H"], ("2026-03-28T11:00:00Z", "2026-03-29T11:00:00Z"))):
            with self.subTest(lines):
                self.assertEqual(self.span(*lines), wanted)

    def test_a_zone_that_only_the_file_describes(self):
        for day, hour in (("20260302", "07"), ("20260702", "06"), ("20261224", "07")):
            self.assertEqual(self.span(f"DTSTART;TZID=Office:{day}T080000", zone=OWN_ZONE)[0][11:13], hour)
        with self.assertRaises(ValueError):
            self.span("DTSTART;TZID=Nowhere:20260302T080000")

    def test_written_zones_have_the_rules_of_the_system(self):
        for name in (ZONE, "America/New_York", "Australia/Sydney", "Asia/Kolkata", "Asia/Jerusalem"):
            own, zone = ical.OwnZone(ical.zone_component(name, 2026)), ZoneInfo(name)
            moment = datetime(2026, 1, 1, tzinfo=timezone.utc)
            while moment.year < 2029:
                self.assertEqual(moment.astimezone(own).replace(tzinfo=None), moment.astimezone(zone).replace(tzinfo=None), name)
                moment += timedelta(hours=7)


class RuleTest(IcalCase):
    def walls(self, rule, start="2026-03-02T09:00", until="2027-12-31"):
        return [f"{each:%m-%d}" for each in ical.Rule(rule, datetime.fromisoformat(start), None).walls(
            datetime.fromisoformat(start), datetime.fromisoformat(until))][:6]

    def test_rules(self):
        for rule, wanted in (
                ("FREQ=DAILY;INTERVAL=10;COUNT=3", ["03-02", "03-12", "03-22"]),
                ("FREQ=WEEKLY;BYDAY=MO,WE;COUNT=4", ["03-02", "03-04", "03-09", "03-11"]),
                ("FREQ=WEEKLY;INTERVAL=2;BYDAY=SU,MO;WKST=SU;COUNT=4", ["03-02", "03-15", "03-16", "03-29"]),
                ("FREQ=WEEKLY;INTERVAL=2;BYDAY=SU,MO;WKST=MO;COUNT=4", ["03-02", "03-08", "03-16", "03-22"]),
                ("FREQ=MONTHLY;BYDAY=1MO;COUNT=3", ["03-02", "04-06", "05-04"]),
                ("FREQ=MONTHLY;BYDAY=-1FR;COUNT=3", ["03-02", "03-27", "04-24"]),
                ("FREQ=MONTHLY;BYMONTHDAY=-1;COUNT=3", ["03-02", "03-31", "04-30"]),
                ("FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1;COUNT=3", ["03-02", "03-31", "04-30"]),
                ("FREQ=YEARLY;BYMONTH=5;BYDAY=2SU;COUNT=2", ["03-02", "05-10"]),
                ("FREQ=YEARLY;BYWEEKNO=20;BYDAY=MO;COUNT=2", ["03-02", "05-11"]),
                ("FREQ=YEARLY;BYYEARDAY=-1;COUNT=2", ["03-02", "12-31"]),
                ("FREQ=DAILY;UNTIL=20260304T090000", ["03-02", "03-03", "03-04"]),
                ("FREQ=DAILY;UNTIL=20260304", ["03-02", "03-03", "03-04"])):
            with self.subTest(rule):
                self.assertEqual(self.walls(rule), wanted)
        # A month without this day is left out.
        self.assertEqual(self.walls("FREQ=MONTHLY;COUNT=3", "2026-01-31T09:00"), ["01-31", "03-31", "05-31"])
        self.assertEqual(ical.Rule("FREQ=YEARLY", datetime(2024, 2, 29), None).walls(datetime(2025, 1, 1), datetime(2029, 1, 1)).__next__(),
                         datetime(2028, 2, 29))

    def test_unknown_rules_show_the_first_date_only(self):
        for rule in ("FREQ=HOURLY", "FREQ=DAILY;BYEASTER=1", "FREQ=WEEKLY;BYDAY=XX", "nonsense", "FREQ=DAILY;INTERVAL=0"):
            found = entry("UID:1", "DTSTART:20260302T080000Z", f"RRULE:{rule}")
            with self.subTest(rule):
                self.assertFalse(found.known)
                self.assertEqual(dates(found), ["2026-03-02T08:00:00Z"])

    def test_rule_of_a_new_event(self):
        wanted = {"all_day": False, "zone": ZONE, "repeat": {"every": "week", "until": "2026-03-29"}}
        self.assertEqual(ical.rule(wanted), "RRULE:FREQ=WEEKLY;UNTIL=20260329T215959Z")
        self.assertEqual(ical.rule({**wanted, "all_day": True}), "RRULE:FREQ=WEEKLY;UNTIL=20260329")


class SeriesTest(IcalCase):
    def test_the_wall_time_stays_when_the_clocks_change(self):
        found = dates(entry(*WEEKLY))
        self.assertEqual((found[0], found[-1], len(found)), ("2026-03-02T08:00:00Z", "2026-04-06T07:00:00Z", 6))

    def test_deleted_added_and_changed_dates(self):
        found = ical.Entry(ics(*WEEKLY, f"EXDATE;TZID={ZONE}:20260309T090000,20260316T090000", "RDATE:20260304T120000Z",
                               "END:VEVENT", "BEGIN:VEVENT", "UID:w", "RECURRENCE-ID:20260323T080000Z", "DTSTART:20260324T100000Z",
                               "END:VEVENT", "BEGIN:VEVENT", "UID:w", f"RECURRENCE-ID;TZID={ZONE}:20260330T090000",
                               "DTSTART:20260330T070000Z", "STATUS:CANCELLED").encode())
        self.assertEqual(dates(found), ["2026-03-02T08:00:00Z", "2026-03-04T12:00:00Z", "2026-03-24T10:00:00Z", "2026-04-06T07:00:00Z"])
        self.assertEqual(found.date("20260323T080000Z").start.stored(), "2026-03-24T10:00:00Z")
        self.assertIsNone(found.date("20260330T070000Z"))
        self.assertIsNone(found.date("20260309T080000Z"))

    def test_change_one_date(self):
        found = entry(*WEEKLY, "X-KEEP:1", "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-PT10M", "END:VALARM")
        found.change("20260309T080000Z", {"title": "Moved", "all_day": False, "starts": "2026-03-10T12:00:00Z",
                                          "ends": "2026-03-10T13:00:00Z", "zone": ZONE})
        found = reread(found)
        date = found.date("20260309T080000Z")
        self.assertEqual((date.component.text("SUMMARY"), date.start.stored(), date.component.value("X-KEEP")),
                         ("Moved", "2026-03-10T12:00:00Z", "1"))
        self.assertIsNone(date.component.line("RRULE"))
        self.assertEqual(ical.reminders(date.component, date.start, date.end), [10])
        self.assertEqual(dates(found)[:3], ["2026-03-02T08:00:00Z", "2026-03-10T12:00:00Z", "2026-03-16T08:00:00Z"])
        self.assertTrue(found.delete_date("20260309T080000Z"))
        self.assertEqual(dates(reread(found))[:2], ["2026-03-02T08:00:00Z", "2026-03-16T08:00:00Z"])

    def test_move_a_series_with_its_changed_and_deleted_dates(self):
        found = entry(*WEEKLY[:3], "RRULE:FREQ=WEEKLY;UNTIL=20260330T070000Z", "SUMMARY:Standup")
        found.delete_date("20260309T080000Z")
        found.change("20260316T080000Z", {"title": "Special"})
        found.change("20260323T080000Z", {"all_day": False, "starts": "2026-03-24T12:00:00Z", "ends": "2026-03-24T13:00:00Z", "zone": ZONE})
        found.change_series({"title": "Daily", "all_day": False, "starts": "2026-03-02T09:30:00Z", "ends": "2026-03-02T11:00:00Z", "zone": ZONE})
        found = reread(found)
        shown = sorted((each.start.stored(), each.end.stored()[11:16], each.component.text("SUMMARY")) for each in found.dates(*MARCH))
        self.assertEqual(shown, [("2026-03-02T09:30:00Z", "11:00", "Daily"), ("2026-03-16T09:30:00Z", "11:00", "Special"),
                                 ("2026-03-24T12:00:00Z", "13:00", "Daily"), ("2026-03-30T08:30:00Z", "10:00", "Daily")])

    def test_the_limit_of_a_moved_series_has_the_form_of_its_start(self):
        times = {"all_day": False, "starts": "2026-03-27T10:00:00Z", "ends": "2026-03-27T11:00:00Z", "zone": ZONE}
        for zone, before, after in (("", "20260330T090000", "20260330T110000"), (f";TZID={ZONE}", "20260330T070000Z", "20260330T090000Z")):
            found = entry("UID:1", f"DTSTART{zone}:20260327T090000", f"RRULE:FREQ=DAILY;UNTIL={before}")
            found.change_series(times)
            self.assertEqual(found.master.value("RRULE"), f"FREQ=DAILY;UNTIL={after}")
            self.assertEqual(len(dates(reread(found))), 4)

    def test_forms_that_are_not_worked_out_show_only_the_first_date(self):
        found = entry(*WEEKLY, "RDATE;VALUE=PERIOD:20260304T080000Z/PT3H")
        self.assertEqual((found.known, len(dates(found))), (False, 1))
        found = ical.Entry(ics(*WEEKLY, "END:VEVENT", "BEGIN:VEVENT", "UID:w", "RECURRENCE-ID;RANGE=THISANDFUTURE:20260309T080000Z",
                               "DTSTART:20260309T090000Z").encode())
        self.assertEqual((found.known, len(dates(found))), (False, 2))

    def test_a_date_as_the_limit_moves_with_the_first_date(self):
        for limit in ("20260303", "20260303;INTERVAL=1"):
            found = entry("UID:1", "DTSTART:20260211T233000Z", "DTEND:20260211T234500Z", f"RRULE:FREQ=DAILY;UNTIL={limit}")
            for hour, day in (("00:30", 12), ("23:30", 11)):
                found.change_series({"all_day": False, "starts": f"2026-02-{day}T{hour}:00Z", "ends": f"2026-02-{day}T{hour[:3]}45:00Z", "zone": "UTC"})
                self.assertEqual(len(list(found.dates(*(model.instant(f"2026-0{month}-01T00:00:00Z") for month in (2, 4))))), 21)
            self.assertIn(f"UNTIL={limit}", found.master.value("RRULE"))

    def test_a_limit_at_the_end_of_time(self):
        for limit in ("99991231T235959Z", "99991231"):
            found = entry("UID:1", f"DTSTART;TZID={ZONE}:20260302T080000", f"RRULE:FREQ=WEEKLY;UNTIL={limit}")
            self.assertGreater(len(dates(found)), 3)
            found.change_series({"all_day": False, "starts": "2026-03-02T20:00:00Z", "ends": "2026-03-02T21:00:00Z", "zone": ZONE})
            self.assertEqual(found.master.value("RRULE"), f"FREQ=WEEKLY;UNTIL={limit}")

    def test_a_zone_needs_yearly_rules(self):
        zone = lambda *rules: (f"BEGIN:VTIMEZONE\r\nTZID:Own\r\nBEGIN:STANDARD\r\nDTSTART:16010101T000000\r\nTZOFFSETFROM:+0100\r\n"
                               "TZOFFSETTO:+0100\r\n" + "".join(f"RRULE:{rule}\r\n" for rule in rules) + "END:STANDARD\r\nEND:VTIMEZONE\r\n")
        event = "UID:1", "DTSTART;TZID=Own:20260302T080000", "RRULE:FREQ=DAILY;COUNT=5"
        many = ",".join(map(str, range(24)))
        for rules, good in (((), True), (("FREQ=YEARLY;UNTIL=17000101T000000Z",), True), (("FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",), True), (("FREQ=DAILY",), False),
                            ((f"FREQ=YEARLY;BYHOUR={many}",), False), (("FREQ=YEARLY",) * 41, False)):
            with self.subTest(rules=rules):
                read = lambda: len(dates(ical.Entry(ics(*event, zone=zone(*rules)).encode())))
                if good:
                    self.assertEqual(read(), 5)
                else:
                    self.assertRaises(ValueError, read)

    def test_too_many_dates_a_day_are_not_worked_out(self):
        every = lambda count: ",".join(map(str, range(count)))
        for rules, known in (((f"BYHOUR={every(24)}",), True), ((f"BYHOUR={every(24)};BYMINUTE={every(60)};BYSECOND={every(60)}",), False),
                             ((f"BYHOUR={every(13)}", f"BYHOUR={every(13)};BYMINUTE=30"), False)):
            found = entry("UID:1", "DTSTART:20260302T000000Z", *(f"RRULE:FREQ=DAILY;{rule}" for rule in rules))
            self.assertEqual((found.known, len(dates(found)) > 1), (known, known))

    def test_only_a_changed_event_counts_as_a_new_revision(self):
        found = entry("UID:1", "DTSTART:20260302T080000Z", "SEQUENCE:4")
        found.change(None, {"reminders": [5]})
        self.assertEqual(found.master.value("SEQUENCE"), "4")
        found.change(None, {"title": "x"})
        self.assertEqual(found.master.value("SEQUENCE"), "5")


class ReminderTest(IcalCase):
    def test_kinds_of_reminders(self):
        alarm = lambda action, trigger: ("BEGIN:VALARM", f"ACTION:{action}", f"TRIGGER{trigger}", "END:VALARM")
        found = entry("UID:1", "DTSTART:20260302T080000Z", "DTEND:20260302T090000Z", *alarm("DISPLAY", ":-PT15M"), *alarm("AUDIO", ":-P1D"),
                      *alarm("EMAIL", ":-PT1H"), *alarm("DISPLAY", ";RELATED=END:PT0S"), *alarm("DISPLAY", ";VALUE=DATE-TIME:20260302T073000Z"))
        self.assertEqual(ical.reminders(found.master, *found.span(found.master)), [-60, 15, 30, 1440])
        found.change(None, {"reminders": [0, 20]})
        found = reread(found)
        self.assertEqual(ical.reminders(found.master, *found.span(found.master)), [0, 20])
        self.assertIn("ACTION:EMAIL", ical.write(found.calendar).decode())

    def test_all_day(self):
        found = entry("UID:1", "DTSTART;VALUE=DATE:20260302", "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-PT15H", "END:VALARM")
        self.assertEqual(ical.reminders(found.master, *found.span(found.master)), [900])


if __name__ == "__main__":
    unittest.main()
