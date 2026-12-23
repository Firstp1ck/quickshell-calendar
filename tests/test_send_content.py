"""Conflicts, series and what the requests hold, sent to the local providers."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from locks import SendLock
import model
from store import Refused
from test_send import APRIL, BOTH, CALENDARS, GOOGLE, MARCH, MICROSOFT, WINDOWS, SendCase, weekly
from test_sync import ZONE


class ConflictTest(SendCase):
    def opened(self, provider, **more):
        event_id = self.add(provider, **more)
        self.sync.run()
        return event_id, self.key(provider, event_id)

    def elsewhere(self, provider, event_id, **changes):
        self.fake.change_event(provider, CALENDARS[provider][0], event_id, changes or None)

    def resolve(self, choice, new_id=None):
        entry = self.entry()
        with self.store() as store:
            store.resolve(entry["operation_id"], choice, entry["theirs"] and entry["theirs"]["version"], new_id)
        self.sync.send()

    def test_only_the_version_moved(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                event_id, key = self.opened(provider)
                self.change(key, title="Brunch")
                self.elsewhere(provider, event_id, colorId="3")
                self.sync.send()
                self.assertEqual((self.edits(), self.take_writes()), ([], [("PATCH", 412), ("PATCH", 200)]))
                self.assertEqual(self.titles_at(provider), ["Brunch"])

    def test_a_version_that_keeps_moving_is_left_for_later(self):
        event_id, key = self.opened(GOOGLE)
        self.change(key, title="Brunch")
        self.fake.fault(method="PATCH", status=412, times=2)
        self.sync.send()
        self.assertEqual((self.edits(), len(self.fake.writes)), ([("waiting", "provider_error", "update")], 2))
        self.sync.send()
        self.assertEqual((self.edits(), self.titles_at(GOOGLE)), ([], ["Brunch"]))

    def test_a_real_change_asks_the_user(self):
        title, place = {GOOGLE: "summary", MICROSOFT: "subject"}, {GOOGLE: "Bern", MICROSOFT: {"displayName": "Bern"}}
        for provider in BOTH:
            for choice, expected in (("keep_mine", ("Brunch", "Bern")), ("keep_theirs", ("Lunch with Tim", "Bern"))):
                with self.subTest(provider=provider, choice=choice):
                    event_id, key = self.opened(provider)
                    self.change(key, title="Brunch")
                    self.elsewhere(provider, event_id, **{title[provider]: "Lunch with Tim", "location": place[provider]})
                    self.sync.send()
                    theirs = self.entry()["theirs"]
                    self.assertEqual((self.edits()[0][0], theirs["title"], theirs["location"]), ("conflict", "Lunch with Tim", "Bern"))
                    self.sync.run()
                    self.assertEqual(self.take_writes(), [("PATCH", 412)])
                    self.resolve(choice)
                    shown = self.at_provider(provider, event_id)
                    location = shown["location"] if provider == GOOGLE else shown["location"]["displayName"]
                    self.assertEqual((self.edits(), shown[title[provider]], location), ([], *expected))
                    self.assertEqual(self.take_writes(), [("PATCH", 200)] if choice == "keep_mine" else [])

    def test_guests_the_user_never_saw_are_not_told(self):
        for provider, guest in ((GOOGLE, {"email": "lea@example.com"}),
                                (MICROSOFT, {"type": "required", "emailAddress": {"address": "lea@example.com"}})):
            with self.subTest(provider=provider):
                event_id, key = self.opened(provider)
                self.change(key, title="Brunch")
                self.elsewhere(provider, event_id, attendees=[guest])
                self.sync.send()
                self.assertEqual((self.edits()[0][0], self.take_writes()), ("conflict", [("PATCH", 412)]))
                self.resolve("keep_mine")
                self.assertEqual((self.edits(), self.take_writes()), ([], [("PATCH", 200)]))

    def test_protection_found_later_is_a_conflict(self):
        meeting, locked = {"isOnlineMeeting": True}, {"locked": True}
        other = {"isOrganizer": False}
        for provider, now, wanted, method in (
                (MICROSOFT, meeting, {"notes": "Mine"}, "PATCH"), (MICROSOFT, other, {"title": "Brunch"}, "PATCH"), (MICROSOFT, other, None, None),
                (GOOGLE, locked, {"title": "Brunch"}, "PATCH"), (GOOGLE, locked, None, "DELETE")):
            with self.subTest(provider=provider, now=now, wanted=wanted):
                event_id, key = self.opened(provider)
                if wanted:
                    self.change(key, **wanted)
                else:
                    self.delete(key)
                self.elsewhere(provider, event_id, **now)
                self.take_writes()
                self.sync.send()
                self.assertEqual((self.edits()[0][0], self.take_writes()), ("conflict", [(method, 412)] if method else []))
                with self.assertRaises(Refused) as caught:
                    self.resolve("keep_mine" if wanted else "delete_anyway")
                self.assertEqual((caught.exception.code, self.edits()[0][0]), ("view_only", "conflict"))
                self.resolve("keep_theirs")
                self.assertEqual((self.edits(), self.take_writes()), ([], []))

    def test_a_meeting_keeps_its_notes_but_not_its_title(self):
        event_id, key = self.opened(MICROSOFT, isOnlineMeeting=True)
        self.change(key, title="Brunch")
        # The window does not offer this, but the edit that waits would take it along.
        self.change(key, notes="Mine")
        self.sync.send()
        self.assertEqual((self.edits()[0][0], self.fake.writes), ("conflict", []))
        self.resolve("keep_theirs")
        self.change(key, title="Brunch")
        self.elsewhere(MICROSOFT, event_id, colorId="3")
        self.sync.send()
        self.assertEqual((self.edits(), self.titles_at(MICROSOFT)), ([], ["Brunch"]))

    def test_an_event_changed_before_its_delete(self):
        for provider, change in ((GOOGLE, {"summary": "Lunch with Tim"}), (MICROSOFT, {"subject": "Lunch with Tim"})):
            for choice, left in (("delete_anyway", 0), ("keep_theirs", 1)):
                with self.subTest(provider=provider, choice=choice):
                    event_id, key = self.opened(provider)
                    self.take_writes()
                    self.delete(key)
                    self.elsewhere(provider, event_id, **change)
                    self.sync.send()
                    self.assertEqual((self.edits()[0][0], self.entry()["theirs"]["title"]), ("conflict", "Lunch with Tim"))
                    # Graph would have deleted it in spite of the old version, so it must not even be asked.
                    self.assertEqual(self.take_writes(), [("DELETE", 412)] if provider == GOOGLE else [])
                    self.resolve(choice)
                    self.assertEqual((self.edits(), self.at_provider(provider, event_id) is not None), ([], bool(left)))

    def test_a_delete_when_only_the_version_moved(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                event_id, key = self.opened(provider)
                self.delete(key)
                self.elsewhere(provider, event_id, colorId="3")
                self.sync.send()
                self.assertEqual((self.edits(), self.at_provider(provider, event_id)), ([], None))

    def test_a_series_made_of_the_event_is_never_touched(self):
        for provider in BOTH:
            for kind, left in (("update", [("conflict", None, "update")]), ("delete", [])):
                with self.subTest(provider=provider, kind=kind):
                    event_id, key = self.opened(provider)
                    self.change(key, start_time="15:00", end_time="16:00") if kind == "update" else self.delete(key)
                    self.elsewhere(provider, event_id, recurrence=["RRULE:FREQ=WEEKLY"] if provider == GOOGLE else weekly())
                    before = self.at_provider(provider, event_id)
                    self.sync.send()
                    self.assertEqual((self.at_provider(provider, event_id), self.edits()), (before, left))
                    if left:
                        self.assertIsNone(self.entry()["theirs"])
                        with self.store() as store, SendLock(self.folder) as lock:
                            store.discard(self.entry()["operation_id"], lock)

    def test_deleted_elsewhere(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                event_id, key = self.opened(provider, **({"description": "Cake"} if provider == GOOGLE else {}))
                self.delete(key)
                self.elsewhere(provider, event_id)
                self.sync.send()
                self.assertEqual(self.edits(), [])
                event_id, key = self.opened(provider)
                self.change(key, title="Brunch")
                self.elsewhere(provider, event_id)
                self.sync.run()
                self.assertEqual((self.edits(), self.entry()["theirs"]), ([("conflict", None, "update")], None))
                self.take_writes()
                again = self.next_id()
                self.resolve("create_again", again)
                body = self.fake.writes[0]["body"]
                self.assertEqual((self.edits(), self.titles_at(provider)), ([], ["Brunch"]))
                self.assertEqual(body["id" if provider == GOOGLE else "transactionId"], again)
                self.assertIsNone(self.at_provider(provider, event_id))
                self.delete(again)
                self.sync.send()

    def test_a_missing_event_is_only_deleted_when_the_calendar_can_be_read(self):
        event_id, key = self.opened(MICROSOFT)
        self.change(key, title="Brunch")
        self.elsewhere(MICROSOFT, event_id)
        # The first read is the one of the event.
        self.fake.fault(method="GET")
        self.fake.fault(method="GET", status=400)
        self.sync.send()
        self.assertEqual(self.edits(), [("waiting", "provider_error", "update")])
        self.sync.send()
        self.assertEqual(self.edits(), [("conflict", None, "update")])


class SeriesTest(SendCase):
    """Most real Microsoft events are dates of a series, timed with a Windows zone name or all-day."""

    def opened(self, provider, **more):
        series_id = self.add_series(provider, **more)
        self.sync.run()
        return series_id

    def starts(self, provider, title="Team"):
        return {day: model.local_times(each, ZONE)["start_time"] for day, each in self.dates(provider, title).items()}

    def clear(self, provider):
        self.fake.providers[provider].calendars[CALENDARS[provider][0]]["events"].clear()

    def test_change_and_delete_one_date(self):
        for provider in BOTH:
            for all_day in (False, True):
                with self.subTest(provider=provider, all_day=all_day):
                    self.opened(provider, all_day=all_day)
                    dates = self.dates(provider)
                    self.assertEqual(len(dates), 9)
                    # One of them is after the clock change of March 29.
                    times = {"start_date": "2026-04-02", "end_date": "2026-04-02"} if all_day else {"start_time": "10:00", "end_time": "10:45"}
                    self.change(dates["2026-04-01"]["key"], title="Moved", **times)
                    self.delete(dates["2026-03-11"]["key"])
                    self.sync.send()
                    self.assertEqual(self.edits(), [])
                    self.sync.run()
                    moved, = self.starts(provider, "Moved").items()
                    self.assertEqual(moved, ("2026-04-02", None) if all_day else ("2026-04-01", "10:00"))
                    self.assertEqual(set(dates) - set(self.dates(provider)), {"2026-03-11", "2026-04-01"})
                    # Google gives every date a new version with each change of the series.
                    self.assertEqual(sorted(self.take_writes()), [("DELETE", 204), ("DELETE", 412), ("PATCH", 200)]
                                     if provider == GOOGLE else [("DELETE", 204), ("PATCH", 200)])
                    self.clear(provider)

    def test_change_the_whole_series(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                series_id = self.opened(provider)
                series = self.load_series(provider, series_id)
                shown = model.local_times(series, ZONE)
                self.assertEqual((shown["start_date"], shown["start_time"]), ("2026-03-04", "09:00"))
                self.change(series["key"], series, title="Everyone", start_time="09:30", end_time="10:15")
                self.fake.requests.clear()
                self.sync.send()
                self.assertEqual((self.edits(), len(self.fake.writes)), ([], 1))
                starts = self.starts(provider, "Everyone")
                self.assertEqual((len(starts), set(starts.values())), (9, {"09:30"}))
                if provider == MICROSOFT:
                    self.assertEqual(self.fake.writes[0]["body"]["start"], {"dateTime": "2026-03-04T09:30:00", "timeZone": WINDOWS})
                # The months were read again, so the stored dates have their new versions.
                self.assertTrue([each for each in self.fake.requests if each["path"].endswith(("/events", "/calendarView"))])
                self.change(self.dates(provider, "Everyone")["2026-03-18"]["key"], title="Only this")
                self.sync.send()
                self.assertEqual((self.edits(), list(self.starts(provider, "Only this"))), ([], ["2026-03-18"]))
                self.clear(provider)
                self.take_writes()

    def test_a_changed_series_shows_its_new_values_until_it_was_read_again(self):
        series = self.load_series(MICROSOFT, self.opened(MICROSOFT))
        self.change(series["key"], series, start_time="08:00", end_time="08:30")
        self.sync._send_all()
        self.assertEqual((self.edits(), set(self.starts(MICROSOFT).values())), ([], {"08:00"}))
        with self.store() as store:
            self.assertFalse(store.range("2026-03-01", "2026-04-01", ZONE)[1]["complete"])

    def test_a_date_with_values_of_its_own_keeps_them_until_it_was_read_again(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                self.clear(provider)
                series_id = self.opened(provider)
                dates, name = self.dates(provider), "summary" if provider == GOOGLE else "subject"
                times = lambda day, clock: {side: {"dateTime": f"{day}T{clock}:00" + "+01:00" * (provider == GOOGLE), "timeZone": ZONE}
                                            for side in ("start", "end")}
                calendar = CALENDARS[provider][0]
                self.fake.change_event(provider, calendar, dates["2026-03-11"]["provider_event_id"], {name: "Special"})
                self.fake.change_event(provider, calendar, dates["2026-03-18"]["provider_event_id"], times("2026-03-19", "15:00"))
                self.sync.run()
                series = self.load_series(provider, series_id)
                self.change(series["key"], series, title="Everyone", start_time="08:00", end_time="08:30")
                expected = {"2026-03-04": "08:00", "2026-03-19": "15:00", "2026-03-25": "08:00", "2026-04-01": "08:00"}
                for state in ("waiting", "sent"):
                    if state == "sent":
                        self.sync._send_all()
                        self.assertEqual(self.edits(), [])
                    self.assertEqual(self.starts(provider, "Special"), {"2026-03-11": "08:00"}, state)
                    self.assertLessEqual(expected.items(), self.starts(provider, "Everyone").items(), state)
                self.sync.send()

    def test_an_all_day_series_keeps_its_dates(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                series = self.load_series(provider, self.opened(provider, all_day=True))
                self.change(series["key"], series, title="Holiday")
                self.sync.send()
                self.assertEqual(self.fake.writes[0]["body"], {"summary" if provider == GOOGLE else "subject": "Holiday"})
                self.assertEqual(len(self.dates(provider, "Holiday")), 9)
                self.take_writes()

    def test_delete_the_whole_series(self):
        for provider in BOTH:
            for all_day in (False, True):
                with self.subTest(provider=provider, all_day=all_day):
                    series_id = self.opened(provider, all_day=all_day)
                    series = self.load_series(provider, series_id)
                    self.delete(series["key"], series)
                    self.sync.send()
                    self.assertEqual((self.edits(), self.at_provider(provider, series_id), self.dates(provider)), ([], None, {}))
                    self.assertEqual(self.take_writes(), [("DELETE", 204)])

    def test_another_changed_date_is_no_conflict(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                self.opened(provider)
                dates = self.dates(provider)
                self.fake.change_event(provider, CALENDARS[provider][0], dates["2026-03-11"]["provider_event_id"],
                                       {"summary" if provider == GOOGLE else "subject": "Other"})
                self.change(dates["2026-03-18"]["key"], location="Bern")
                self.sync.send()
                self.assertEqual(self.edits(), [])
                # Google gives every date the version of the series.
                self.assertEqual(len(self.take_writes()), 2 if provider == GOOGLE else 1)

    def test_a_series_changed_elsewhere(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                series_id = self.opened(provider)
                series = self.load_series(provider, series_id)
                self.change(series["key"], series, title="Everyone")
                self.fake.change_event(provider, CALENDARS[provider][0], series_id,
                                       {"location": "Bern" if provider == GOOGLE else {"displayName": "Bern"}})
                self.sync.send()
                self.assertEqual((self.edits(), self.entry()["theirs"]["location"]), ([("conflict", None, "update")], "Bern"))
                with self.store() as store:
                    store.resolve(self.entry()["operation_id"], "keep_mine", self.entry()["theirs"]["version"])
                self.sync.send()
                self.assertEqual((self.edits(), len(self.dates(provider, "Everyone"))), ([], 9))
                self.take_writes()

    def test_a_new_series(self):
        self.sync.run()
        for provider in BOTH:
            for all_day in (False, True):
                with self.subTest(provider=provider, all_day=all_day):
                    times = {"start_time": None, "end_time": None, "all_day": True} if all_day else {}
                    self.create(provider, title="Course", repeat={"every": "week", "until": "2026-04-09"}, **times)
                    self.fake.fault(method="POST", drop=True)
                    self.sync.send()
                    # The last day belongs to the series, also when the clocks change before it.
                    days = ["2026-03-12", "2026-03-19", "2026-03-26", "2026-04-02", "2026-04-09"]
                    self.assertEqual((self.edits(), self.starts(provider, "Course")),
                                     ([], dict.fromkeys(days, None if all_day else "09:00")))
                    self.assertEqual(self.take_writes()[0][0], "POST")
                    self.clear(provider)
                    self.sync.run()


class ContentTest(SendCase):
    """What the requests hold."""

    def opened(self, provider, **more):
        event_id = self.add(provider, **more)
        self.sync.run()
        return self.key(provider, event_id)

    def sent(self):
        self.take, self.fake.writes = self.fake.writes, []
        self.sync.send()
        self.assertEqual(self.edits(), [])
        write, = self.fake.writes
        return write

    def test_only_changed_fields_of_exactly_the_version_seen(self):
        for provider, name, version, more in (
                (GOOGLE, "summary", '"1"', {"description": "<b>Cake</b>"}),
                (MICROSOFT, "subject", 'W/"1"', {"body": {"contentType": "html", "content": "<b>Cake</b>"}})):
            with self.subTest(provider=provider):
                write = self.change(self.opened(provider, **more), title="Brunch") and self.sent()
                self.assertEqual((write["body"], write["headers"]["If-Match"]), ({name: "Brunch"}, version))

    def test_guests_are_told_of_a_save_and_a_delete_but_not_of_a_reminder(self):
        guest = {"attendees": [{"email": "lea@example.com"}]}
        for more, expected in ((guest, "all"), ({}, "none")):
            with self.subTest(**more):
                key = self.opened(GOOGLE, **more)
                notice = lambda: self.sent()["query"]["sendUpdates"]
                self.change(key, reminders=[5])
                self.assertEqual(notice(), "none")
                self.change(key, title="Brunch", reminders=[10])
                self.assertEqual(notice(), expected)
                self.delete(key)
                self.assertEqual(notice(), expected)

    def test_a_move_into_another_month_shows_in_both(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                self.fake.requests.clear()
                key = self.opened(provider)
                self.change(key, start_date="2026-04-20", end_date="2026-04-20")
                self.sync.send()
                self.assertEqual(list(self.dates(provider, "Lunch")), ["2026-04-20"])
                for month in (MARCH, APRIL):
                    self.sync.failed.clear()
                    self.load((CALENDARS[provider][1], month))
                    self.assertEqual(list(self.dates(provider, "Lunch")), ["2026-04-20"])

    def test_reminders_on_google(self):
        mail, popup = {"method": "email", "minutes": 60}, lambda minutes: {"method": "popup", "minutes": minutes}
        self.fake.add_calendar(GOOGLE, "home", "Home", main=True, default_reminders=[popup(30), mail])
        custom = lambda *entries: {"useDefault": False, "overrides": list(entries)}
        for before, wanted, expected in (
                ({"useDefault": True}, [], custom(mail)), ({"useDefault": True}, [0], custom(popup(0), mail)),
                (custom(popup(5), {**mail, "minutes": 9}), [1440], custom(popup(1440), {**mail, "minutes": 9})),
                (custom(popup(5), popup(7)), [5], custom(popup(5))), (custom(popup(5), mail), None, {"useDefault": True})):
            with self.subTest(before=before, wanted=wanted):
                key = self.opened(GOOGLE, reminders=before)
                self.change(key, reminders=wanted)
                event_id = self.sent()["path"].rsplit("/", 1)[1]
                self.assertEqual(self.at_provider(GOOGLE, event_id)["reminders"], expected)
                with self.store() as store:
                    self.assertEqual(store.find(key)["reminders"], [30] if wanted is None else wanted)

    def test_reminders_on_microsoft(self):
        key = self.opened(MICROSOFT, isReminderOn=True, reminderMinutesBeforeStart=15)
        for wanted, expected in (([60], {"isReminderOn": True, "reminderMinutesBeforeStart": 60}), ([], {"isReminderOn": False}),
                                 ([0], {"isReminderOn": True, "reminderMinutesBeforeStart": 0})):
            with self.subTest(wanted=wanted):
                self.change(key, reminders=wanted)
                self.assertEqual(self.sent()["body"], expected)
                with self.store() as store:
                    self.assertEqual(store.find(key)["reminders"], wanted)

    def test_several_and_unusual_reminders_stay_when_something_else_changes(self):
        entries = [{"method": "popup", "minutes": each} for each in (7, 90)]
        key = self.opened(GOOGLE, reminders={"useDefault": False, "overrides": entries})
        self.change(key, title="Brunch")
        self.assertEqual(self.sent()["body"], {"summary": "Brunch"})
        with self.store() as store:
            self.assertEqual(store.find(key)["reminders"], [7, 90])

    def test_a_reminder_for_one_date_and_for_the_series(self):
        for provider in BOTH:
            with self.subTest(provider=provider):
                series_id = self.add_series(provider)
                self.sync.run()
                self.change(self.dates(provider)["2026-03-11"]["key"], reminders=[5])
                self.sent()
                self.sync.run()
                self.assertEqual([day for day, each in self.dates(provider).items() if each["reminders"] == [5]], ["2026-03-11"])
                series = self.load_series(provider, series_id)
                self.change(series["key"], series, reminders=[20])
                write = self.sent()
                self.assertTrue(write["path"].endswith(series_id))
                self.assertEqual(self.dates(provider)["2026-03-18"]["reminders"], [20])

    def test_the_reminder_of_a_new_event_that_waits(self):
        self.sync.run()
        for provider in BOTH:
            for first, second in ((None, [15]), ([15], None), ([15], [])):
                with self.subTest(provider=provider, first=first, second=second):
                    key = self.create(provider, reminders=first)
                    self.change(key, reminders=second)
                    write = self.sent()
                    self.assertEqual(write["method"], "POST")
                    shown = write["body"].get("reminders") if provider == GOOGLE else write["body"].get("isReminderOn")
                    popups = [{"method": "popup", "minutes": each} for each in second or []]
                    self.assertEqual(shown, ({"useDefault": second is None, "overrides": None if second is None else popups})
                                     if provider == GOOGLE else None if second is None else bool(second))

    def test_a_reminder_changed_elsewhere_is_a_conflict(self):
        for provider, change in ((GOOGLE, {"reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 45}]}}),
                                 (MICROSOFT, {"isReminderOn": True, "reminderMinutesBeforeStart": 45})):
            with self.subTest(provider=provider):
                key = self.opened(provider)
                with self.store() as store:
                    event_id = store.find(key)["provider_event_id"]
                self.change(key, reminders=[5])
                self.fake.change_event(provider, CALENDARS[provider][0], event_id, change)
                self.sync.send()
                self.assertEqual((self.edits()[0][0], self.entry()["theirs"]["reminders"]), ("conflict", [45]))
                with self.store() as store:
                    store.resolve(self.entry()["operation_id"], "keep_mine", self.entry()["theirs"]["version"])
                self.sync.send()
                with self.store() as store:
                    self.assertEqual((self.edits(), store.find(key)["reminders"]), ([], [5]))

    def test_the_reminder_of_a_series_with_the_calendar_default(self):
        self.fake.add_calendar(GOOGLE, "home", "Home", main=True, default_reminders=[{"method": "popup", "minutes": 10}])
        series_id = self.add_series(GOOGLE)
        self.sync.run()
        loaded = self.load_series(GOOGLE, series_id)
        self.assertEqual(loaded["reminders"], [10])
        elsewhere = {"reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 40}]}}
        for series in (loaded, {**loaded, "reminders": None}):
            with self.subTest(known=series["reminders"]):
                self.fake.change_event(GOOGLE, "home", series_id, {"reminders": {"useDefault": True, "overrides": None}})
                series["version"] = self.at_provider(GOOGLE, series_id)["etag"]
                self.change(series["key"], series, reminders=[20])
                self.fake.change_event(GOOGLE, "home", series_id, elsewhere)
                self.sync.send()
                self.assertEqual((self.edits()[0][0], self.entry()["theirs"]["reminders"]), ("conflict", [40]))
                with self.store() as store:
                    store.resolve(self.entry()["operation_id"], "keep_theirs", self.entry()["theirs"]["version"])

    def test_a_default_reminder_is_no_conflict(self):
        self.fake.add_calendar(GOOGLE, "home", "Home", main=True, default_reminders=[{"method": "popup", "minutes": 10}])
        key = self.opened(GOOGLE)
        with self.store() as store:
            event_id = store.find(key)["provider_event_id"]
        self.change(key, title="Brunch")
        self.fake.change_event(GOOGLE, "home", event_id, {"colorId": "3"})
        self.sync.send()
        self.assertEqual((self.edits(), self.titles_at(GOOGLE)), ([], ["Brunch"]))

    def test_nothing_private_is_logged(self):
        self.sync.run()
        for provider in BOTH:
            self.create(provider, title="Secret dinner")
            self.fake.fault(method="POST", status=400)
        with patch("sys.stderr") as log:
            self.sync.send()
        text = "".join(str(call.args[0]) for call in log.write.call_args_list)
        for private in ("Secret", "Rigi", "marker-", "127.0.0.1", "example.com"):
            self.assertNotIn(private, text)


if __name__ == "__main__":
    unittest.main()
