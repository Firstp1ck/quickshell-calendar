import contextlib
import io
import json
import locale
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from outside import OutsideCase, ROOT, Store, TEAM, ZONE, event, local, new_event
import agenda

NOW = "2026-03-10T09:30"


def rows(tooltip):
    """The visible text of each line that has some."""
    return [each.rstrip() for each in "".join(ET.fromstring(tooltip).itertext()).split("\n") if each.strip()]


class AgendaCase(OutsideCase):
    def tooltip(self, now=NOW):
        return json.loads(agenda.line(self.folder, local(now)))["tooltip"]

    def shown(self, now=NOW):
        """The lines below the heading."""
        return rows(self.tooltip(now))[1:]


class TimelineTest(AgendaCase):
    def test_text_and_heading_have_the_local_date(self):
        self.seed()
        line = agenda.line(self.folder, local(NOW))
        self.assertEqual(line.count(b"\n"), 1)
        self.assertEqual(json.loads(line)["text"], "Tue 10 Mar 2026 | 09:30")
        self.assertEqual(rows(self.tooltip()), ["TUE    10 March", "No events in the next 31 days"])

    def test_today_then_the_next_days_that_have_events(self):
        self.seed(event("a", "2026-03-10T15:00:00Z", "2026-03-10T16:00:00Z", "Tea"),
                  event("b", "2026-03-10", "2026-03-11", "Holiday"),
                  event("c", "2026-03-13T08:00:00Z", "2026-03-13T09:00:00Z", "Dentist"),
                  event("d", "2026-03-24", "2026-03-25", "Trip"), event("e", "2026-03-25", "2026-03-26", "Fourth day"))
        self.assertEqual(self.shown(), ["Today   Holiday", "        16:00 Tea", "FRI     09:00 Dentist", "TUE 24  Trip", "WED 25  Fourth day"])

    def test_ended_events_are_left_out_and_running_ones_stay(self):
        self.seed(event("a", "2026-03-10T07:00:00Z", "2026-03-10T08:30:00Z", "Ended"),
                  event("b", "2026-03-10T08:00:00Z", "2026-03-10T08:31:00Z", "Running"),
                  event("c", "2026-03-10T08:30:00Z", "2026-03-10T08:30:00Z", "Moment"),
                  event("d", "2026-03-09", "2026-03-10", "Yesterday"))
        self.assertEqual(self.shown(), ["Today   09:00 Running", "        09:30 Moment"])
        self.assertEqual(self.shown("2026-03-10T09:31"), ["No events in the next 31 days"])

    def test_a_short_event_ends_at_its_real_end(self):
        self.seed(event("a", "2026-03-10T08:30:45Z", "2026-03-10T08:31:00Z", "Short"))
        self.assertEqual(self.shown("2026-03-10T09:30:59"), ["Today   09:30 Short"])
        self.assertEqual(self.shown("2026-03-10T09:31"), ["No events in the next 31 days"])

    def test_a_long_event_is_on_each_day_with_its_time_on_the_first(self):
        self.seed(event("a", "2026-03-10T21:00:00Z", "2026-03-11T23:00:00Z", "Night"),
                  event("b", "2026-03-09", "2026-03-12", "Fair"))
        self.assertEqual(self.shown(), ["Today   Fair", "        22:00 Night", "WED     Fair", "        Night"])

    def test_sixteen_events_at_most(self):
        # Seven events a day. Only the last day that is shown can have more.
        for count, more in ((16, []), (19, ["       +3 more"]), (28, ["       +5 more"])):
            with self.subTest(count=count):
                self.seed(*(event(f"e{n}", f"2026-03-{10 + n // 7}T{12 + n % 7}:00:00Z", f"2026-03-{10 + n // 7}T20:00:00Z") for n in range(count)))
                shown = self.shown()
                self.assertEqual(sum("Lunch" in each for each in shown), 16)
                self.assertEqual(shown[16:], more)

    def test_waiting_edits_show_and_hidden_things_do_not(self):
        self.seed(event("a", "2026-03-10T15:00:00Z", "2026-03-10T16:00:00Z", "Old"),
                  event("b", "2026-03-10T16:00:00Z", "2026-03-10T17:00:00Z", "Deleted"),
                  event("c", "2026-03-10T16:00:00Z", "2026-03-10T17:00:00Z", "Deleted elsewhere"))
        self.update(1, "a", title="New", start_time="17:00", end_time="18:00")
        self.delete(2, "b")
        self.deleted_elsewhere(4, "c")
        self.create(3, new_event("2026-03-10T17:00:00Z", "2026-03-10T18:00:00Z", "Waiting"))
        self.assertEqual(self.shown(), ["Today   17:00 New", "        18:00 Waiting"])
        self.switch_off()
        self.assertEqual(self.shown(), ["No events in the next 31 days"])

    def test_hidden_calendar(self):
        self.seed(event("a", "2026-03-10T15:00:00Z", "2026-03-10T16:00:00Z"))
        self.hide()
        self.assertEqual(self.shown(), ["No events in the next 31 days"])


class DrawingTest(AgendaCase):
    def bars(self):
        return re.findall(r"<span background='(#\w+)' foreground='(#\w+)'>(.*?)</span>", self.tooltip())

    def test_markup_and_control_characters_in_titles(self):
        self.seed(event("a", "2026-03-10", "2026-03-11", "</b><span size='99pt'>A & \"B\"\x1b[1m\nnext\u202e"))
        self.assertEqual(self.shown(), ["Today   </b><span size='99pt'>A & \"B\"[1m next"])

    def test_an_event_without_a_title(self):
        self.seed(event("a", "2026-03-10", "2026-03-11", " \n"))
        self.assertEqual(self.shown(), ["Today   No title"])

    def test_a_bar_has_the_color_of_the_account(self):
        self.seed(event("a", "2026-03-10", "2026-03-11"))
        with Store(self.folder) as store:
            color = store.accounts()[0]["color"]
        self.assertEqual(self.bars()[0][:2], (color, agenda.LIGHT))

    def test_an_event_in_several_calendars_is_one_bar_with_every_color(self):
        self.seed(event("a", "2026-03-10", "2026-03-11", "Fair"), event("b", "2026-03-11", "2026-03-12", "Trip"))
        self.seed(event("a", "2026-03-10", "2026-03-11", "Fair"), calendar=TEAM)
        self.assertEqual(self.shown(), ["Today   Fair", "WED     Trip"])
        both = [{**event("a", "2026-03-10", "2026-03-11", "Fair"), "key": name, "calendar_id": name, "account_id": name,
                 "color": color, "entry": None} for name, color in (("a", "#112233"), ("b", "#445566"), ("c", "#112233"))]
        shown = agenda.tooltip(both, local(NOW), ZONE)
        self.assertEqual(re.findall("background='(#[^']+)'", shown), ["#112233", "#445566"])
        line = "".join(ET.fromstring(shown).itertext()).split("\n")[-1]
        self.assertEqual(len(line), agenda.LABEL_CELLS + agenda.BAR_CELLS)

    def test_text_color_is_the_readable_one(self):
        self.assertEqual([agenda.text_color(each) for each in ("#ffe066", "#ffffff", "#000000", "#0b8043")],
                         [agenda.DARK, agenda.DARK, agenda.LIGHT, agenda.LIGHT])

    def test_text_is_cut_and_padded_by_display_width(self):
        # Expected results counted by hand, for eight cells.
        for text, expected in {"abc": "abc     ", "abcdefgh": "abcdefgh", "abcdefghi": "abcdefg…", "会議会議": "会議会議",
                               "会議会議会": "会議会… ", "e\u0301" * 9: "e\u0301" * 7 + "…", "👩‍💻👍🏽🇨🇭": "👩‍💻👍🏽🇨🇭  ",
                               "👩‍💻👍🏽🇨🇭❤️x": "👩‍💻👍🏽🇨🇭… "}.items():
            with self.subTest(text=text):
                self.assertEqual(agenda.fit(text, 8), expected)

    @unittest.skipUnless("de_CH.utf8" in subprocess.run(["locale", "-a"], capture_output=True, text=True, timeout=10).stdout,
                         "needs the locale de_CH")
    def test_the_heading_follows_the_system_locale(self):
        self.addCleanup(locale.setlocale, locale.LC_TIME, locale.setlocale(locale.LC_TIME))
        locale.setlocale(locale.LC_TIME, "de_CH.UTF-8")
        self.seed(event("a", "2026-03-11", "2026-03-12"))
        self.assertEqual(rows(self.tooltip()), ["DI     10. März", "MI      Lunch"])


class TroubleTest(AgendaCase):
    def test_a_missing_database_is_not_made(self):
        self.assertEqual(self.shown(), ["No calendar data yet. Open the calendar to set it up."])
        self.assertFalse(self.folder.exists())

    def test_locked_broken_and_foreign_databases(self):
        self.seed(event("a", "2026-03-10", "2026-03-11"))
        path = self.folder / "calendar.sqlite3"
        good = path.read_bytes()
        problem = ["The calendar cannot be read right now."]
        with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as other, contextlib.redirect_stderr(io.StringIO()) as log:
            other.execute("PRAGMA locking_mode = EXCLUSIVE")
            other.execute("BEGIN EXCLUSIVE")
            self.assertEqual(self.shown(), problem)
        self.assertEqual(log.getvalue(), "reading the calendar failed: OperationalError\n")
        self.assertEqual(self.shown(), ["Today   Lunch"])
        for content in (b"marker " * 2000, good[:5000], b""):
            path.write_bytes(content)
            with contextlib.redirect_stderr(io.StringIO()) as log:
                self.assertEqual(self.shown(), problem)
            self.assertNotIn("marker", log.getvalue())
            self.assertEqual(path.read_bytes(), content)
        path.write_bytes(good)
        self.assertEqual(self.shown(), ["Today   Lunch"])

    def test_reading_changes_nothing(self):
        self.seed(event("a", "2026-03-10", "2026-03-11"))
        before = (self.folder / "calendar.sqlite3").read_bytes()
        seen = agenda.signature(self.folder)
        self.shown()
        self.assertEqual(agenda.signature(self.folder), seen)
        self.assertEqual((self.folder / "calendar.sqlite3").read_bytes(), before)


class RunTest(AgendaCase):
    def test_writes_at_each_minute_and_after_a_change_only(self):
        self.seed()
        output, waits = io.BytesIO(), []
        moments = [local(f"2026-03-10T09:30:{second}") for second in ("10", "12", "14", "59.500000")] + [local("2026-03-10T09:31")]
        lines = []

        def wait(seconds):
            waits.append(seconds)
            lines.append(output.getvalue().count(b"\n"))
            moments.pop(0)
            if len(waits) == 2:
                self.seed(event("a", "2026-03-10", "2026-03-11"))
            return not moments
        agenda.run(self.folder, output, lambda: moments[0], wait)
        self.assertEqual(lines, [1, 1, 2, 2, 3])
        self.assertEqual(waits, [2, 2, 2, 0.5, 2])
        written = [json.loads(each) for each in output.getvalue().splitlines()]
        self.assertEqual([rows(each["tooltip"])[1] for each in written], ["No events in the next 31 days"] + ["Today   Lunch"] * 2)
        self.assertTrue(written[2]["text"].endswith("09:31"))

    def test_the_program_ends_quietly_with_its_reader(self):
        self.seed()
        process = subprocess.Popen([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import agenda; agenda.main()",
                                    str(ROOT / "quickshell/calendar")], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(process.kill)
        self.assertIn("|", json.loads(process.stdout.readline())["text"])
        process.stdout.close()
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertEqual(process.stderr.read(), b"")
        process.stderr.close()


if __name__ == "__main__":
    unittest.main()
