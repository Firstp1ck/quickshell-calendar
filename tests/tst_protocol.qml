import QtQuick
import QtTest
import "../quickshell/calendar/layout.js" as Layout

// Reading the fixtures needs QML_XHR_ALLOW_FILE_READ=1 in the environment.
TestCase {
    name: "Protocol"

    function fixture(name) {
        const request = new XMLHttpRequest()
        request.open("GET", Qt.resolvedUrl("fixtures/protocol/" + name + ".json"), false)
        request.send()
        verify(request.responseText, "Set QML_XHR_ALLOW_FILE_READ=1 to read " + name)
        return JSON.parse(request.responseText)
    }

    function test_every_message_loads_data() {
        return ["accounts", "calendars", "delete_event", "discard_edit", "error_bad_request", "error_invalid",
                "error_missing_program", "error_not_found", "error_settings_changed", "error_unknown_request", "event", "hello", "install",
                "load_series", "open_accounts", "open_link", "push_changed", "push_status", "range", "resolve_conflict",
                "resolve_conflict_create_again", "save_event_change", "save_event_new", "save_event_series",
                "save_settings", "send_edits", "set_account_enabled", "set_calendar_visible", "settings",
                "sync"].map(name => ({tag: name}))
    }
    function test_every_message_loads(data) {
        const message = fixture(data.tag)
        if (message.push) verify(["changed", "status"].includes(message.push.event))
        else compare(typeof message.reply.ok, "boolean")
    }
    function test_month_can_be_laid_out() {
        const reply = fixture("range").reply
        const grid = Layout.monthGrid("2026-03-01", fixture("hello").reply.settings.first_weekday)
        compare(grid[0].date, reply.start)
        compare(Layout.addDays(grid[41].date, 1), reply.end)
        const days = Layout.daySegments(reply.events, grid.map(each => each.date))
        const titles = date => days[grid.findIndex(each => each.date === date)].map(each => each.event.title)
        compare(titles("2026-03-01"), ["Ski week"])
        compare(titles("2026-03-04"), [])
        compare(titles("2026-03-07"), ["Night train to Hamburg"])
        compare(titles("2026-03-10"), ["Birthday Tim", "Quarter planning", "Design review", "Interview", "School concert"])
        compare(titles("2026-03-22"), ["Training camp"])
        const busy = Layout.overlapColumns(days[grid.findIndex(each => each.date === "2026-03-10")])
        compare(busy.map(each => [each.column, each.columns]), [[0, 3], [1, 3], [2, 3], [0, 1]])
    }
}
