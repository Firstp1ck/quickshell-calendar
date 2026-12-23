#!/usr/bin/env python3
"""Draw every view and state from the protocol fixtures to PNG files, without opening a window.

Usage: tests/render_views.py FOLDER [SCENE...]. Dates follow the locale of the environment.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/protocol"
SIZES = ((860, 640), (680, 500))
SECONDS = 120
# The program on PATH can be the one of Qt 5.
RUNNER = shutil.which("qmltestrunner", path="/usr/lib/qt6/bin") or "qmltestrunner"

# Each scene starts from the month of the fixtures at 10:20 on 2026-03-10. `open` opens an event by title.
SCENES = {
    "month": "",
    "month-synced": "synced()",
    "month-crowded": "crowded()",
    "month-merged": "merged()",
    "week-merged": "merged(); app.show('week')",
    "event-merged": "merged(); open('Quarter planning')",
    "event-merged-delete": "merged(); open('Quarter planning'); click('delete')",
    "month-event-focused": "app.pick('2026-03-10'); key(Qt.Key_Tab)",
    "week": "app.show('week')",
    "week-edits": "app.pick('2026-03-17'); app.show('week')",
    "week-crowded": "crowded(); app.show('week')",
    "week-clock-change": "app.pick('2026-03-29'); app.show('week'); scroll(0)",
    "week-over-month-border": "synced(); app.pick('2026-04-01'); app.show('week')",
    "week-empty": "synced(); range([]); app.show('week')",
    "week-event-focused": "app.show('week'); key(Qt.Key_Down); key(Qt.Key_Down)",
    "day": "app.show('day')",
    "day-all-day": "app.pick('2026-03-18'); app.show('day')",
    "day-midnight": "app.show('day'); midnight()",
    "event": "open('Quarter planning')",
    "event-guests-notes": "open('Dinner with Lea')",
    "event-online-meeting": "open('Team meeting')",
    "event-view-only": "open('Interview')",
    "event-waiting": "open('Pottery course')",
    "event-failed": "open('Budget 2027')",
    "event-conflict": "open('Workshop with Bern')",
    "event-gone": "open('Safety training, part 1')",
    "event-new-discard": "open('Pottery course'); click('discard')",
    "event-held": "synced(); held(); open('Handover')",
    "event-series-busy": "failed('series_busy', 'Another edit of this series is open.'); open('Budget 2027')",
    "event-delete": "open('Dinner with Lea'); click('delete')",
    "event-delete-which": "open('Team meeting'); click('delete')",
    "event-delete-series": "open('Team meeting'); click('delete'); click('answer-load-delete'); reply('load_series')",
    "event-whole-series-delete": "wholeSeries({}); click('delete')",
    "event-whole-series-discard": "wholeSeries({}); click('discard')",
    "conflict-whole-series": "wholeSeries({state: 'conflict', choices: ['delete_anyway', 'keep_theirs'],"
                             " theirs: Object.assign({}, app.events.find(each => each.title === 'Workshop with Bern').edit.theirs, {guests: 6})})",
    "conflict-series-date": "seriesConflict(); open('Exception title')",
    "event-not-found": "open('Quarter planning'); app.receive({event: 'changed', what: ['events']}); range([]);"
                       " reply('error_not_found', {}, 'event')",
    "event-loading-series": "open('Team meeting'); click('edit-button'); click('answer-edit-series')",
    "conflict-delete": "deletedConflict(); open('Workshop with Bern')",
    "conflict-long": "longConflict(); open('Workshop with Bern')",
    "editor-new": "app.addEvent('2026-03-12')",
    "editor-new-all-day": "app.addEvent('2026-03-12', '')",
    "editor-new-repeats": "app.addEvent('2026-03-12', '18:00'); type('edit-title', 'Choir'); pickValue('repeat', 'week'); type('until', '2026-06-25'); type('edit-location', 'Parish hall')",
    "editor-reminder-list": "app.addEvent('2026-03-12', '18:00'); type('edit-title', 'Choir'); click('reminder')",
    "editor-change": "edit('Quarter planning')",
    "editor-guests-notes": "edit('Dinner with Lea'); type('edit-notes', 'Bring the photos and the game')",
    "editor-notes-view-only": "open('Team meeting'); click('edit-button'); click('answer-edit-date')",
    "editor-series": "editSeries(); type('start-time', '10'); key(Qt.Key_Tab)",
    "editor-error": "app.addEvent('2026-03-29', '01:30'); type('edit-title', 'Night walk'); type('start-time', '2:30'); refused()",
    "editor-refused": "edit('Quarter planning'); type('edit-title', 'Planning'); refused('not_found', 'This event no longer exists.')",
    "editor-refused-no-calendar": "edit('Pick up parcel'); type('edit-title', 'Parcel'); onlyOffice();"
                                  " refused('not_found', 'This event no longer exists.'); findChild(app, 'editor').save()",
    "editor-error-warnings": "edit('Dinner with Lea'); type('edit-notes', 'Bring the photos and the game'); refused('busy', 'The calendar is busy. Try again in a moment.')",
    "editor-whole-series": "wholeSeries({}); click('edit-button'); type('start-time', '10')",
    "editor-saving": "edit('Quarter planning'); type('edit-title', 'Planning'); findChild(app, 'editor').save(); key(Qt.Key_Escape)",
    "editor-discard": "edit('Quarter planning'); type('edit-title', 'Planning'); key(Qt.Key_Escape)",
    "editor-long": "crowded(); edit(longTitle)",
    "event-deleting": "open('Return library books')",
    "event-long": "crowded(); open(longTitle)",
    "loading": "status({offline: false}); app.pick('2026-05-10')",
    "offline-not-loaded": "range([], {complete: false, loading: false, read_at: null})",
    "error": "app.receive({event: 'changed', what: ['settings']}); fail()",
    "helper-stopped": "app.disconnected()",
    "accounts-first": "synced(); range([]); app.accountSeen = false; accounts([])",
    "accounts-first-missing": "synced(); range([]); app.accountSeen = false; accounts([]); click('add-account'); reply('error_missing_program', {}, 'open_accounts')",
    "accounts-first-two": "synced(); range([]); app.accountSeen = false; accounts([]); accounts(two())",
    "accounts-first-install": "synced(); range([]); app.accountSeen = false; app.installed = false; accounts([]); accounts(two())",
    "accounts-first-installed": "synced(); range([]); app.accountSeen = false; app.installed = false; accounts([]); accounts(two());"
                                " click('welcome-install-button'); reply('install')",
    "accounts-first-unavailable": "synced(); range([]); app.accountSeen = false; accounts([], {code: 'goa_unavailable', message: 'GNOME Online Accounts does not answer.'})",
    "accounts": "app.openAccounts()",
    "accounts-discard": "app.openAccounts(); click('discard-44444444444444444444444444444444')",
    "accounts-discard-series": "accounts(ofSeries()); app.openAccounts(); click('discard-44444444444444444444444444444444')",
    "accounts-many": "many(); app.openAccounts()",
    "accounts-many-end": "many(); app.openAccounts(); wait(30); findChild(app, 'accountsPage').scroll(100)",
    "accounts-problem": "synced(); accounts(two()); app.openAccounts(); findChild(app, 'accountsPage').scroll(100);"
                        " click('background-sync'); reply('error_settings_changed', {}, 'save_settings'); reply('settings', {installed: true})",
    "accounts-not-installed": "synced(); accounts(two()); app.openAccounts(); app.installed = false; wait(30); findChild(app, 'accountsPage').scroll(100)",
    "accounts-off": "synced(); range([]); accounts(two('off'))",
    "accounts-none": "synced(); range([]); accounts([])",
    "settings-loading": "app.openAccounts(); wait(30); app.disconnected(); app.connected(); findChild(app, 'accountsPage').scroll(100)",
    "sign-in": "synced(); status({offline: false, waiting: 0, held: 0, failed: 0, conflicts: 0})",
}

PAGE = """
import QtQuick
import QtTest
import "%(app)s"

Item {
    id: stage
    width: 860
    height: 640
    App { id: app; active: true; anchors.fill: parent; clock: () => test?.clockNow ?? new Date() }

    TestCase {
        id: test
        name: "Render"
        when: windowShown
        readonly property var fixtures: (%(fixtures)s)
        readonly property string longTitle: "Preparation of the yearly meeting of all regional groups, including travel, rooms and catering for everybody"
        property var last: ({})
        property var clockNow: new Date(2026, 2, 10, 10, 20)

        Connections {
            target: app
            function onRequest(message) { test.last[message.request] = message }
        }
        function reply(name, more, request) {
            app.receive(Object.assign({}, test.fixtures[name].reply, {reply: last[request ?? name].id}, more))
        }
        function status(changes) { app.receive(Object.assign({}, fixtures.push_status.push, changes)) }
        function start() {
            clockNow = new Date(2026, 2, 10, 10, 20)
            app.disconnected()
            app.receive({})
            app.tick()
            app.saving = null
            app.page = "calendar"
            app.view = "month"
            app.cursor = "2026-03-10"
            app.report("")
            app.firstRun = false
            app.cameFrom = ""
            app.connected()
            status({})
            reply("hello", {installed: true})
            reply("calendars")
            accounts(fixtures.accounts.reply.accounts)
            range(fixtures.range.reply.events)
            wait(1)
            app.focusPage()
        }
        function accounts(list, problem) {
            if (!app.accountsAsked) app.askAccounts()
            reply("accounts", {accounts: list, goa_problem: problem ?? null})
        }
        function range(events, coverage, same) {
            app.sendRange()
            app.receive({reply: last.range.id, ok: true, generation: last.range.generation, start: "2026-02-23", end: "2026-04-06",
                         coverage: coverage ?? {complete: true, loading: false, read_at: "2026-03-09T08:30"}, events: events, same: same ?? []})
        }
        // Two accounts without edits. The second one was just added.
        function two(state) {
            return fixtures.accounts.reply.accounts.slice(0, 2).map((each, index) => Object.assign({}, each,
                {edits: [], state: state ?? "active", synced_at: index ? null : "2026-03-10T10:19"}))
        }
        function many() {
            const [work, home, club, old] = fixtures.accounts.reply.accounts
            const extra = {account: "extra", color: "#6a1b9a", attention: false, edits: [], synced_at: "2026-03-10T10:19", problem: null, state: "active", provider: "google"}
            const list = [work, home, club,
                Object.assign({}, extra, {label: "secretary.of.the.regional.association.for.outdoor.education@very-long-company-name.example.com"}),
                Object.assign({}, extra, {account: "goa", label: "tim@example.com", state: "off_in_goa", provider: "ms_graph"}),
                Object.assign({}, extra, {account: "off", label: "lea@example.com", state: "off"}), old]
            accounts(list)
            app.askCalendars()
            const calendars = fixtures.calendars.reply.calendars.concat(["Courses", "Rooms and equipment of the regional office in the main building",
                "Holidays", "Travel"].map((name, index) => ({calendar: "c" + index, account: "extra", name: name, color: extra.color, writable: index !== 2, visible: index !== 1})))
            reply("calendars", {calendars: calendars})
        }
        function synced() {
            status({offline: false, synced_at: "2026-03-10T10:19", waiting: 0, held: 0, failed: 0, conflicts: 0, sign_in: []})
        }
        function crowded() {
            const base = fixtures.range.reply.events.find(each => each.title === "Quarter planning")
            const more = Array.from({length: 5}, (_, index) => Object.assign({}, base, {key: "more" + index, color: ["#ad1457", "#b34700"][index %% 2],
                title: "Trip " + (index + 1), all_day: true, start_date: "2026-03-0" + (9 - index), end_date: "2026-03-1" + (1 + index),
                start_time: null, end_time: null}))
            const long = Object.assign({}, base, {key: "long", title: longTitle, start_time: "10:05", end_time: "17:30",
                location: "Kongresshaus Zürich, Claridenstrasse 5, 8002 Zürich", organizer: "Regional office for events and communication",
                notes: Array.from({length: 30}, (_, line) => "Line " + (line + 1) + " of <b>plain</b> notes").join("\\n")})
            more.push(Object.assign({}, fixtures.range.reply.events.find(each => each.title === "Workshop with Bern"),
                {key: "edited", start_date: "2026-03-10", end_date: "2026-03-10", start_time: "10:10", end_time: "12:00"}))
            range(more.concat(fixtures.range.reply.events, [long]))
        }
        // Some events are also in the calendars of the other accounts.
        function merged() {
            const events = fixtures.range.reply.events
            const homes = fixtures.calendars.reply.calendars
            const more = ["Quarter planning", "Birthday Tim", "Ski week", "Design review"].map(title => {
                const event = events.find(each => each.title === title)
                const others = homes.filter((each, index) => each.color !== event.color
                    && homes.findIndex(other => other.color === each.color) === index).slice(0, title === "Design review" ? 1 : 9)
                return [event, ...others.map(each => Object.assign({}, event, {key: title + each.calendar,
                    calendar: each.calendar, account: each.account, color: each.color}))]
            })
            range(events.concat(...more.map(group => group.slice(1))), null, more.map(group => group.map(each => each.key)))
        }
        // The events with other values for one of them.
        function changed(title, change) {
            const events = JSON.parse(JSON.stringify(fixtures.range.reply.events))
            change(events.find(each => each.title === title))
            range(events)
        }
        function held() { changed("Handover", event => event.edit.state = "held") }
        function failed(code, message) { changed("Budget 2027", event => Object.assign(event.edit, {code: code, message: message})) }
        function deletedConflict() {
            changed("Workshop with Bern", event => {
                Object.assign(event.edit, {operation: "delete", changed: [], choices: ["delete_anyway", "keep_theirs"]})
                Object.assign(event.edit.theirs, {start_time: "13:00", title: event.title, guests: 6})
            })
        }
        function longConflict() {
            changed("Workshop with Bern", event => {
                Object.assign(event, {title: "Workshop with Bern", notes: "Agenda\n- Introduction and goals\n- Results of the second quarter"})
                Object.assign(event.edit, {changed: ["title", "location", "notes", "times"]})
                Object.assign(event.edit.theirs, {title: longTitle, notes: Array.from({length: 14}, (_, line) => "Line " + (line + 1) + " of <b>plain</b> notes").join("\n"),
                    end_date: "2026-03-18", end_time: "12:00", reminders: [10]})
            })
        }
        function click(name) { wait(30); mouseClick(findChild(app, name)); wait(30) }
        function type(name, text) {
            wait(30)
            const field = findChild(app, name)
            field.forceActiveFocus()
            field.text = text
        }
        function pickValue(name, value) { findChild(app, name).chosen(value) }
        function edit(title) { open(title); click("edit-button") }
        function editSeries() {
            open("Team meeting")
            click("edit-button")
            click("answer-edit-series")
            reply("load_series")
        }
        // A failed change of a whole series, as the accounts page opens it.
        function wholeSeries(edit) {
            const failed = app.events.find(each => each.title === "Budget 2027").edit
            app.openEvent(Object.assign({}, fixtures.load_series.reply.series,
                {series: false, edit: Object.assign({}, failed, {scope: "series"}, edit)}))
        }
        function seriesConflict() {
            const event = app.events.find(each => each.title === "Workshop with Bern")
            const edit = Object.assign({}, event.edit, {scope: "series", changed: ["title"]})
            const list = JSON.parse(JSON.stringify(fixtures.accounts.reply.accounts))
            list[0].edits = [Object.assign({}, fixtures.load_series.reply.series, {series: false, title: "My series title", edit: edit})]
            accounts(list)
            changed("Team meeting", each => Object.assign(each, {title: "Exception title", edit: edit}))
        }
        function ofSeries() {
            const list = JSON.parse(JSON.stringify(fixtures.accounts.reply.accounts))
            for (const event of list[0].edits) event.edit.scope = "series"
            return list
        }
        function onlyOffice() {
            app.askCalendars()
            reply("calendars", {calendars: fixtures.calendars.reply.calendars.slice(0, 1)})
        }
        function refused(code, message) {
            findChild(app, "editor").save()
            if (code) app.receive({reply: last.save_event.id, ok: false, code: code, message: message})
            else reply("error_invalid", {}, "save_event")
        }
        function open(title) { app.openEvent(app.events.find(each => each.title === title)) }
        function midnight() {
            wait(20)
            clockNow = new Date(2026, 2, 10, 23, 59)
            app.tick()
            findChild(app, "time").showWorkday()
            clockNow = new Date(2026, 2, 11, 0, 0)
            app.tick()
        }
        function key(code) { wait(20); keyClick(code) }
        function scroll(y) { wait(20); findChild(app, "hours").contentY = y }
        function fail() { app.receive({reply: last.settings.id, ok: false, code: "database", message: "The calendar data was written by a newer version."}) }

        function test_render_data() { return %(rows)s }
        function test_render(data) {
            stage.width = data.width
            stage.height = data.height
            mouseMove(stage, 1, 1)
            start()
            scenes[data.scene]()
            // Longer than the delay of the loading message.
            wait(500)
            const image = grabImage(stage)
            image.save(data.file)
        }
        readonly property var scenes: ({%(scenes)s})
    }
}
"""


def render(folder, scenes):
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"tag": f"{scene} {width}", "scene": scene, "width": width, "height": height,
             "file": str(folder / f"{scene}-{width}x{height}.png")} for scene in scenes for width, height in SIZES]
    for row in rows:
        Path(row["file"]).unlink(missing_ok=True)
    fixtures = {path.stem: json.loads(path.read_text()) for path in FIXTURES.glob("*.json")}
    page = PAGE % {"app": (ROOT / "quickshell/calendar").as_uri(), "fixtures": json.dumps(fixtures), "rows": json.dumps(rows),
                   "scenes": ", ".join(f"{json.dumps(name)}: () => {{ {code} }}" for name, code in SCENES.items())}
    with tempfile.TemporaryDirectory() as temporary:
        source = Path(temporary) / "tst_render.qml"
        source.write_text(page)
        done = subprocess.run([RUNNER, "-input", source], timeout=SECONDS, capture_output=True, text=True,
                              env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software",
                                   "QT_FORCE_STDERR_LOGGING": "1"})
    missing = [row["file"] for row in rows if not Path(row["file"]).is_file()]
    if done.returncode or missing or "WARN" in done.stdout:
        sys.exit(done.stdout + done.stderr + "".join(f"\nmissing: {each}" for each in missing))
    for row in rows:
        print(row["file"])


if __name__ == "__main__":
    if len(sys.argv) < 2 or not set(sys.argv[2:]) <= set(SCENES):
        sys.exit(__doc__)
    render(sys.argv[1], sys.argv[2:] or SCENES)
