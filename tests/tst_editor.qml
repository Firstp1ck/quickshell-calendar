import QtQuick
import QtTest
import "../quickshell/calendar"
import "../quickshell/calendar/words.js" as Words

Item {
    id: stage
    width: 860
    height: 640
    App {
        id: app
        anchors.fill: parent
        active: false
        clock: () => new Date(2026, 2, 10, 10, 20)
        onRequest: message => checks.sent.push(message)
    }

    TestCase {
        id: checks
        name: "Editor"
        when: windowShown
        property var sent: []
        property var fixtures: ({})
        readonly property var editor: findChild(app, "editor")
        SignalSpy { id: dismissed; target: app; signalName: "dismiss" }

        function initTestCase() {
            for (const name of ["hello", "range", "accounts", "calendars", "load_series", "event", "save_event_change", "save_event_new",
                                "save_event_series", "error_invalid", "push_status"]) {
                const request = new XMLHttpRequest()
                request.open("GET", Qt.resolvedUrl("fixtures/protocol/" + name + ".json"), false)
                request.send()
                verify(request.responseText, "Set QML_XHR_ALLOW_FILE_READ=1")
                fixtures[name] = JSON.parse(request.responseText)
            }
        }
        function init() {
            app.quits = false
            app.saving = null
            app.disconnected()
            app.page = "calendar"
            app.show("month")
            app.pick("2026-03-10")
            wait(5)
            connect()
            dismissed.clear()
        }
        function connect() {
            sent = []
            app.connected()
            answer("hello")
            answer("calendars")
            answer("accounts")
            answer("range")
        }
        function asked(name) { return sent.filter(message => message.request === name) }
        function answer(name, changes) {
            if (name === "range") wait(1)
            const request = asked(name).pop()
            verify(request, "no request " + name)
            const more = name === "range" ? {start: request.start, end: request.end, generation: request.generation} : {}
            app.receive(Object.assign({}, fixtures[name]?.reply ?? {ok: true}, {reply: request.id}, more, changes))
        }
        function refuse(code, message, field) { answer("save_event", {ok: false, code: code, message: message, field: field}) }
        function part(name) { return findChild(app, name) }
        function find(title) { return app.events.find(event => event.title === title) }
        function changed(title, values) {
            return app.events.map(event => event.title === title ? Object.assign({}, event, values) : event)
        }
        function click(name) {
            wait(20)
            mouseClick(part(name))
        }
        function type(name, text) {
            part(name).forceActiveFocus()
            part(name).text = text
        }
        function edit(title) {
            app.openEvent(find(title))
            click("edit-button")
            compare(app.page, "editor")
        }
        function editSeries() {
            app.openEvent(find("Team meeting"))
            click("edit-button")
            click("answer-edit-series")
            answer("load_series")
        }
        function save() {
            keyClick(Qt.Key_S, Qt.ControlModifier)
            return asked("save_event").pop()
        }
        function warnings() { return editor.warnings.join(" ") }

        function test_new_event() {
            app.pick("2026-03-28")
            keyClick(Qt.Key_N)
            tryVerify(() => part("edit-title").activeFocus)
            for (const key of [Qt.Key_H, Qt.Key_D, Qt.Key_W]) keyClick(key)
            compare([app.page, part("edit-title").text], ["editor", "hdw"])
            part("all-day").forceActiveFocus()
            for (const key of [Qt.Key_D, Qt.Key_N, Qt.Key_Delete, Qt.Key_Down]) keyClick(key)
            compare([app.page, app.cursor, part("edit-title").text], ["editor", "2026-03-28", "hdw"])
            type("edit-title", "Hike")
            type("edit-location", "Rigi")
            click("all-day")
            part("repeat").chosen("year")
            part("calendar").chosen("525e399e8929790800261b08")
            const request = save()
            const wanted = fixtures.save_event_new.request
            verify(/^[0-9a-f]{32}$/.test(request.operation_id))
            compare(request.fields, Object.assign({}, wanted.fields, {reminders: null}))
            for (const name of ["key", "scope", "calendar", "seen"]) compare(request[name], wanted[name], name)
            answer("save_event")
            compare([app.page, app.cursor], ["calendar", "2026-03-28"])
        }
        function test_start_values() {
            app.addEvent("2026-03-10")
            compare([editor.fields().start_time, editor.fields().end_time], ["11:00", "12:00"])
            compare(editor.calendar, fixtures.calendars.reply.default_calendar)
            app.addEvent("2026-03-12")
            compare(editor.fields().start_time, "09:00")
            app.addEvent("2026-03-12", "23:30")
            compare([editor.fields().end_date, editor.fields().end_time], ["2026-03-13", "00:30"])
        }
        function test_click_on_an_empty_slot() {
            app.show("week")
            wait(20)
            const grid = part("time")
            grid.scrollTo(0)
            const place = part("hours").mapToItem(app, 0, 0)
            mouseClick(app, place.x + 54 + grid.columnWidth * 3.5, place.y + 44 * 2.6)
            compare([app.page, app.cursor], ["editor", "2026-03-12"])
            compare([editor.fields().start_time, editor.fields().end_time], ["02:30", "03:30"])
            keyClick(Qt.Key_Escape)
            compare(app.page, "calendar")
            const row = part("all-day-row")
            mouseClick(row, grid.columnWidth * 4.5, 5)
            compare([editor.fields().all_day, editor.fields().start_date, editor.fields().start_time], [true, "2026-03-13", null])
        }
        function test_without_a_calendar_there_is_no_editor() {
            app.receive({event: "changed", what: ["calendars"]})
            answer("calendars", {default_calendar: null})
            keyClick(Qt.Key_N)
            compare([app.page, app.notices[0].text], ["calendar", "There is no calendar for new events."])
        }
        function test_change_sends_the_opened_event() {
            edit("Pick up parcel")
            tryVerify(() => part("edit-title").activeFocus)
            verify(!part("save").enabled && !part("calendar").visible && !part("repeat").visible)
            save()
            compare(asked("save_event").length, 0)
            type("edit-title", "Pick up two parcels")
            type("start-time", "1030")
            editor.reminders = fixtures.save_event_change.request.fields.reminders
            const request = save()
            compare(request.fields, fixtures.save_event_change.request.fields)
            compare(request.seen, find("Pick up parcel"))
            compare([request.key, request.calendar], [request.seen.key, null])
        }
        function test_untouched_text_stays_exact() {
            const notes = "One\r\nTwo\u2028Three"
            app.openEditor(Object.assign({}, find("Pick up parcel"), {notes: notes}), Object.assign({}, find("Pick up parcel"), {notes: notes}), false)
            verify(!editor.dirty)
            type("edit-title", "Parcel")
            compare(editor.fields().notes, notes)
            compare(editor.changed, ["title"])
        }
        function test_typed_days_and_times_data() {
            return [
                {tag: "iso", day: "2026-04-05", time: "9", date: "2026-04-05", clock: "09:00"},
                {tag: "locale", day: Words.dayText("2026-04-05"), time: "9.15", date: "2026-04-05", clock: "09:15"},
                {tag: "without year", day: Words.dayText("2026-04-05").replace(/\D*2026\D*/, ""), time: "0915", date: "2026-04-05", clock: "09:15"},
                {tag: "wrong", day: "30.30.2026", time: "25:00", date: "30.30.2026", clock: "25:00"}
            ]
        }
        function test_typed_days_and_times(data) {
            compare([Words.readDay(data.day, "2026-01-01"), Words.readTime(data.time)], [data.date, data.clock])
        }
        function test_end_follows_the_start() {
            edit("Quarter planning")
            type("start-time", "23")
            keyClick(Qt.Key_Tab)
            compare([editor.fields().end_date, editor.fields().end_time], ["2026-03-11", "00:30"])
            type("start-day", "2026-03-20")
            keyClick(Qt.Key_Tab)
            compare(editor.fields().end_date, "2026-03-21")
            part("start-day").forceActiveFocus()
            keyClick(Qt.Key_Up)
            compare([editor.fields().start_date, editor.fields().end_date], ["2026-03-21", "2026-03-22"])
            // Ending at midnight does not add a day.
            type("start-time", "22:30")
            click("all-day")
            compare([editor.fields().start_date, editor.fields().end_date], ["2026-03-21", "2026-03-21"])
            click("all-day")
            compare([editor.fields().start_time, editor.fields().end_time], ["22:30", "23:30"])
        }
        function test_error_on_its_field() {
            app.addEvent("2026-03-29", "01:30")
            type("start-time", "02:30")
            save()
            verify(!part("form").contentItem.children[0].enabled)
            const reply = fixtures.error_invalid.reply
            refuse(reply.code, reply.message, reply.field)
            verify(part("start-time").activeFocus)
            compare(asked("save_event").length, 1)
            compare(part("remark-when").text, fixtures.error_invalid.reply.message)
            verify(part("start-time").invalid && !part("end-time").invalid)
            compare(part("remarks").text, "")
            const first = asked("save_event")[0].operation_id
            type("start-time", "03:30")
            compare(part("remark-when").text, "")
            compare(save().operation_id, first)
        }
        function test_unreadable_day_is_left_to_the_helper() {
            app.addEvent("2026-03-12")
            type("start-day", "soon")
            compare(save().fields.start_date, "soon")
        }
        function test_scope_question_and_series() {
            app.openEvent(find("Team meeting"))
            click("edit-button")
            compare([app.page, part("question").text], ["event", "Change this date or the whole series?"])
            keyClick(Qt.Key_Escape)
            compare([app.page, part("event").asking], ["event", ""])
            click("edit-button")
            click("answer-edit-series")
            compare(asked("load_series")[0].key, find("Team meeting").key)
            compare(part("question").text, "Loading the series…")
            const series = Object.assign({}, fixtures.load_series.reply, {reply: asked("load_series")[0].id})
            click("answer-")
            app.receive(series)
            compare([app.page, part("event").asking], ["event", ""])
            click("edit-button")
            click("answer-edit-series")
            answer("load_series")
            compare(app.page, "editor")
            verify(!part("start-day").visible && !part("all-day").visible && !part("repeat").visible && !part("edit-notes").enabled)
            type("start-time", "09:30")
            const request = save()
            const wanted = fixtures.save_event_series.request
            for (const name of ["key", "scope", "calendar", "fields", "seen"]) compare(request[name], wanted[name], name)
        }
        function test_this_date_opens_the_date() {
            app.openEvent(find("Team meeting"))
            click("edit-button")
            click("answer-edit-date")
            compare([app.page, editor.scope, editor.seen.key], ["editor", "event", find("Team meeting").key])
            compare(asked("load_series").length, 0)
        }
        function test_series_that_cannot_be_loaded() {
            app.openEvent(find("Team meeting"))
            click("edit-button")
            click("answer-edit-series")
            answer("load_series", {ok: false, code: "offline", message: "No connection."})
            compare([app.page, part("event").asking, app.notices[0].text], ["event", "", "No connection."])
        }
        function test_warnings() {
            edit("Dinner with Lea")
            compare(warnings(), "")
            part("reminder").chosen([30])
            compare([editor.changed, warnings()], [["reminders"], ""])
            type("edit-title", "Dinner")
            compare(warnings(), "2 guests will be notified.")
            type("edit-notes", "Bring the photos")
            compare(warnings(), "2 guests will be notified. Changed notes lose their formatting.")
            app.page = "calendar"
            wait(5)
            editSeries()
            // Whether Microsoft tells guests about a reminder is not known.
            part("reminder").chosen([30])
            compare(warnings(), "6 guests will be notified.")
            type("start-time", "10")
            verify(warnings().includes("Dates you changed or deleted on their own"))
            type("edit-title", "Meeting")
            verify(!warnings().includes("Titles"))
            editor.accounts = app.accounts.map(each => Object.assign({}, each, {provider: "google"}))
            verify(warnings().includes("Titles you changed on single dates"))
            editor.accounts = app.accounts.map(each => Object.assign({}, each, {provider: "webdav"}))
            verify(!warnings().includes("Dates you changed") && !warnings().includes("Titles"))
            editor.accounts = Qt.binding(() => app.accounts ?? [])
        }
        function test_reminder_choices() {
            const texts = () => editor.reminderOptions.map(each => each.text)
            app.addEvent("2026-03-12")
            compare(texts(), ["Calendar default", "None", "At start", "5 minutes before", "10 minutes before", "15 minutes before",
                              "30 minutes before", "1 hour before", "2 hours before", "1 day before"])
            compare(part("reminder").displayText, "Calendar default")
            editor.accounts = app.accounts.map(each => Object.assign({}, each, {provider: "owncloud"}))
            compare([texts()[0], texts().length, part("reminder").displayText, editor.fields().reminders], ["None", 9, "None", []])
            editor.accounts = Qt.binding(() => app.accounts ?? [])
            app.page = "calendar"
            wait(5)
            edit("Quarter planning") // Microsoft
            compare([texts()[0], texts().length, part("reminder").displayText], ["None", 9, "None"])
            app.page = "calendar"
            wait(5)
            edit("Dinner with Lea") // Google
            compare([texts()[0], texts().pop(), part("reminder").displayText],
                ["Calendar default", "10 minutes, 45 minutes before", "10 minutes, 45 minutes before"])
            type("edit-title", "Dinner")
            compare(save().fields.reminders, [10, 45])
            app.page = "calendar"
            wait(5)
            edit("Birthday Tim")
            compare(part("reminder").displayText, "On the day at 09:00")
        }
        function test_list_keeps_its_value_with_other_choices() {
            edit("Quarter planning")
            type("edit-title", "Planning")
            save()
            refuse("not_found", "This event no longer exists.", null)
            compare([editor.reminders, part("reminder").displayText], [[], "None"])
            click("reminder")
            compare(part("reminder").highlightedIndex, 1)
            keyClick(Qt.Key_Escape)
        }
        function test_choosing_from_the_list() {
            app.addEvent("2026-03-12")
            click("reminder")
            keyClick(Qt.Key_Down)
            keyClick(Qt.Key_Escape)
            compare([app.page, part("reminder").popup.visible, editor.asking], ["editor", false, false])
            compare(editor.reminders, null)
            click("reminder")
            keyClick(Qt.Key_Down)
            keyClick(Qt.Key_Down)
            keyClick(Qt.Key_Return)
            compare([editor.reminders, part("reminder").displayText], [[0], "At start"])
        }
        function test_status_line_asks_before_the_draft_goes() {
            app.receive(fixtures.push_status.push)
            for (const name of ["signIn", "leads-1 not sent"]) {
                edit("Quarter planning")
                type("edit-title", "Planning")
                click(name)
                compare([app.page, editor.asking], ["editor", true])
                click("answer-keep")
                compare([app.page, part("edit-title").text], ["editor", "Planning"])
                click(name)
                click("answer-discard")
                compare(app.page, "accounts")
                keyClick(Qt.Key_Escape)
                // Without a change nothing is lost.
                edit("Quarter planning")
                click(name)
                compare(app.page, "accounts")
                keyClick(Qt.Key_Escape)
            }
            // The next question is about Back again.
            edit("Quarter planning")
            type("edit-title", "Planning")
            click("signIn")
            click("answer-keep")
            click("back")
            click("answer-discard")
            compare(app.page, "event")
        }
        function test_changed_draft_asks_before_it_goes() {
            edit("Quarter planning")
            keyClick(Qt.Key_Escape)
            compare([app.page, app.opened.title], ["event", "Quarter planning"])
            click("edit-button")
            type("edit-title", "Planning")
            keyClick(Qt.Key_Escape)
            compare([app.page, editor.asking], ["editor", true])
            keyClick(Qt.Key_Escape)
            compare([app.page, editor.asking, part("edit-title").text], ["editor", false, "Planning"])
            click("back")
            click("answer-discard")
            compare([app.page, asked("save_event").length], ["event", 0])
        }
        function test_draft_survives_hiding_and_changes() {
            edit("Quarter planning")
            type("edit-title", "Planning")
            click("close")
            compare(dismissed.count, 1)
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: []})
            compare([app.page, part("edit-title").text], ["editor", "Planning"])
            // Closing the standalone window would lose it.
            app.quits = true
            click("close")
            compare([dismissed.count, editor.asking], [1, true])
            // A save without an answer would be lost too.
            click("answer-keep")
            save()
            click("close")
            compare([dismissed.count, editor.asking], [1, false])
        }
        function test_lost_reply_repeats_the_same_save() {
            app.addEvent("2026-03-12")
            type("edit-title", "Choir")
            const first = save()
            app.disconnected()
            verify(!part("save").enabled)
            connect()
            compare(asked("save_event").length, 1)
            const again = asked("save_event")[0]
            for (const name of ["operation_id", "fields", "key"]) compare(again[name], first[name], name)
            answer("save_event")
            compare(app.page, "calendar")
            app.disconnected()
            connect()
            compare(asked("save_event").length, 0)
        }
        function test_draft_survives_a_restart() {
            app.addEvent("2026-03-12")
            type("edit-title", "Choir")
            app.disconnected()
            verify(!part("save").enabled)
            connect()
            compare([app.page, part("edit-title").text, part("save").enabled], ["editor", "Choir", true])
            compare(asked("save_event").length, 0)
        }
        function test_unanswered_save_cannot_be_left() {
            app.addEvent("2026-03-12")
            type("edit-title", "Choir")
            app.receive(fixtures.push_status.push)
            const first = save()
            for (const leave of [() => keyClick(Qt.Key_Escape), () => click("back"), () => click("signIn")]) {
                leave()
                compare([app.page, editor.asking], ["editor", false])
            }
            app.disconnected()
            app.connected()
            answer("hello")
            compare(asked("save_event").pop().operation_id, first.operation_id)
            answer("save_event")
            compare(app.page, "calendar")
        }
        function test_deleted_elsewhere_becomes_a_new_event() {
            edit("Pick up parcel")
            type("edit-title", "Parcel")
            const first = save()
            refuse("not_found", "This event no longer exists.", null)
            compare(part("remarks").text, "This event was deleted or moved to a date far away. Saving makes a new event.")
            compare(part("save").text, "Save as new event")
            // The button still says it when the message is gone.
            type("edit-title", "Parcels")
            compare([part("remarks").text, part("save").text], ["", "Save as new event"])
            type("edit-title", "Parcel")
            const again = save()
            compare([again.key, again.seen, again.calendar, again.fields.title], [null, null, first.seen.calendar, "Parcel"])
            verify(again.operation_id !== first.operation_id)
            answer("save_event")
            app.addEvent("2026-03-12")
            compare(part("save").text, "Save")
        }
        function test_missing_event_that_is_not_deleted_keeps_the_draft_data() {
            return [{tag: "account_inactive"}, {tag: "busy"}]
        }
        function test_missing_event_that_is_not_deleted_keeps_the_draft(data) {
            edit("Pick up parcel")
            type("edit-title", "Parcel")
            const first = save()
            refuse(data.tag, "Not now.", null)
            compare([part("remarks").text, part("edit-title").text], ["Not now.", "Parcel"])
            const again = save()
            compare([again.operation_id, again.key, again.seen], [first.operation_id, first.key, first.seen])
        }
        function test_deleted_event_without_its_calendar_asks_for_one() {
            edit("Pick up parcel")
            type("edit-title", "Parcel")
            const home = save().seen.calendar
            const other = fixtures.calendars.reply.calendars.filter(each => each.calendar !== home)
            app.receive({event: "changed", what: ["calendars"]})
            answer("calendars", {calendars: other})
            refuse("not_found", "This event no longer exists.", null)
            compare([editor.calendar, part("calendar").displayText], ["", ""])
            save()
            compare(asked("save_event").length, 1)
            compare(part("remark-calendar").text, "Choose a calendar.")
            part("calendar").chosen(other[0].calendar)
            compare(save().calendar, other[0].calendar)
        }
        function test_warnings_stay_beside_an_error() {
            edit("Dinner with Lea")
            type("edit-notes", "Bring cake")
            const warning = part("warnings").text
            compare(warning, "2 guests will be notified. Changed notes lose their formatting.")
            save()
            refuse("busy", "The calendar is busy.", null)
            verify(part("warnings").visible && part("remarks").visible)
            compare([part("remarks").text, part("warnings").text], ["The calendar is busy.", warning])
        }
        function test_series_keeps_its_dates_while_times_change() {
            app.openEvent(find("Team meeting"))
            click("edit-button")
            click("answer-edit-series")
            answer("load_series", {series: Object.assign({}, fixtures.load_series.reply.series, {start_time: "22:00", end_time: "23:30"})})
            for (const [name, text] of [["start-time", "23:00"], ["end-time", "23:45"]]) {
                type(name, text)
                keyClick(Qt.Key_Tab)
            }
            const fields = save().fields
            compare([fields.start_date, fields.start_time, fields.end_date, fields.end_time], ["2026-01-05", "23:00", "2026-01-05", "23:45"])
        }
        function test_early_years_stay() {
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: changed("Quarter planning", {start_date: "0099-03-20", end_date: "0099-03-20"})})
            edit("Quarter planning")
            type("edit-title", "Planning")
            const fields = save().fields
            compare([fields.start_date, fields.end_date], ["0099-03-20", "0099-03-20"])
        }
        function test_changed_again_takes_the_new_values() {
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: changed("Pottery course", {repeat: null, series: false})})
            edit("Pottery course")
            type("edit-title", "Pottery")
            save()
            refuse("changed_again", "This event was saved in the meantime. Open it again.", null)
            const sent = {key: "sent", version: "\"1\"", location: "Studio 4", edit: null}
            answer("range", {events: changed("Pottery course", sent)})
            answer("event", {event: app.events.find(event => event.key === "sent")})
            compare(part("remarks").text, "This event changed in the meantime. Check it and save again.")
            compare([part("edit-title").text, part("edit-location").text, editor.changed], ["Pottery", "Studio 4", ["title"]])
            const again = save()
            compare([again.key, again.seen.version, again.fields.location], ["sent", "\"1\"", "Studio 4"])
        }
        function test_draft_of_a_sent_series_does_not_become_one_date() {
            edit("Pottery course")
            type("edit-title", "Pottery")
            save()
            refuse("changed_again", "The series was saved in the meantime.", null)
            answer("range", {events: changed("Pottery course", {key: "date", version: "\"1\"", edit: null, repeat: null})})
            answer("event", {event: app.events.find(event => event.key === "date")})
            compare([app.page, part("edit-title").text, part("remarks").text], ["editor", "Pottery", "The series was saved in the meantime."])
            compare(editor.seen.edit.operation, "create")
        }
        function test_changed_series_is_loaded_again() {
            editSeries()
            type("edit-title", "Meeting")
            save()
            refuse("changed_again", "The series changed. Open it again.", null)
            compare(asked("load_series").map(each => each.key), [find("Team meeting").key, find("Team meeting").key])
            const series = Object.assign({}, fixtures.load_series.reply.series, {version: "\"team-8\"", start_time: "08:00"})
            answer("load_series", {series: series})
            const again = save()
            compare([again.seen.version, again.scope, again.fields.start_time, again.fields.title], ["\"team-8\"", "series", "08:00", "Meeting"])
        }
        function test_everything_fits_the_smallest_window() {
            stage.width = 680
            stage.height = 500
            app.addEvent("2026-03-12")
            part("repeat").chosen("week")
            wait(50)
            for (const name of ["edit-title", "start-day", "start-time", "end-day", "end-time", "all-day", "until", "calendar", "save"]) {
                const item = part(name)
                const place = item.mapToItem(app, 0, 0)
                verify(place.x >= 16 && place.x + item.width <= 664, name)
            }
            for (const name of ["start-day", "end-time", "until"]) verify(part(name).contentWidth <= part(name).width - 12, name)
            stage.width = 860
            stage.height = 640
        }
        function test_tab_reaches_every_field_and_shows_it() {
            stage.height = 420
            app.addEvent("2026-03-12")
            tryVerify(() => part("edit-title").activeFocus)
            for (const name of ["start-day", "start-time", "end-day", "end-time", "all-day", "repeat", "reminder", "calendar",
                                "edit-location", "edit-notes", "save"]) {
                keyClick(Qt.Key_Tab)
                verify(part(name).activeFocus, name)
                if (name === "save") break
                const top = part(name).mapToItem(part("form"), 0, 0).y
                verify(top >= 0 && top + Math.min(34, part(name).height) <= part("form").height, name + " " + top)
            }
            stage.height = 640
        }
    }
}
