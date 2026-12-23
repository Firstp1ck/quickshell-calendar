import QtQuick
import QtTest
import "../quickshell/calendar"

Item {
    id: stage
    width: 860
    height: 640
    App {
        id: app
        anchors.fill: parent
        active: false
        clock: () => checks.now
        onRequest: message => checks.sent.push(message)
    }
    Entry { id: typed; y: 600; width: 100 }

    TestCase {
        id: checks
        name: "App"
        when: windowShown
        property var now: new Date(2026, 2, 10, 10, 20)
        property var sent: []
        property var fixtures: ({})
        SignalSpy { id: dismissed; target: app; signalName: "dismiss" }

        function initTestCase() {
            for (const name of ["hello", "range", "accounts", "calendars", "push_status", "event"]) {
                const request = new XMLHttpRequest()
                request.open("GET", Qt.resolvedUrl("fixtures/protocol/" + name + ".json"), false)
                request.send()
                verify(request.responseText, "Set QML_XHR_ALLOW_FILE_READ=1")
                fixtures[name] = JSON.parse(request.responseText)
            }
        }
        function init() {
            now = new Date(2026, 2, 10, 10, 20)
            app.active = false
            app.disconnected()
            app.firstRun = false
            app.accountSeen = false
            app.show("month")
            app.tick()
            app.pick("2026-03-10")
            wait(1)
            sent = []
            app.connected()
            answer("hello")
            answer("calendars")
            answer("accounts")
            answer("range")
            app.focusPage()
            sent = []
            dismissed.clear()
        }
        function asked(name) { return sent.filter(message => message.request === name) }
        // Answer the newest request of this name with its fixture.
        function answer(name, changes) {
            if (name === "range") wait(1) // ranges are asked for a moment later
            const request = asked(name).pop()
            verify(request, "no request " + name)
            const more = name === "range" ? {start: request.start, end: request.end, generation: request.generation} : {}
            app.receive(Object.assign({}, fixtures[name].reply, {reply: request.id}, more, changes))
        }
        function status(changes) { app.receive(Object.assign({}, fixtures.push_status.push, changes)) }
        function part(name) { return findChild(app, name) }
        function find(title) { return app.events.find(event => event.title === title) }
        function notices() { return app.notices.map(each => each.text) }

        function test_start_asks_for_everything_once() {
            app.disconnected()
            app.connected()
            compare(sent.map(message => message.request), ["hello"])
            answer("hello", {settings: {default_calendar: null, first_weekday: "sunday", background_sync: true, reminders: true}})
            tryCompare(app, "firstDay", "2026-03-01")
            answer("range")
            wait(20)
            compare(asked("range").length, 1)
            answer("calendars")
            answer("accounts")
            const range = asked("range").pop()
            compare([range.start, range.end], ["2026-03-01", "2026-04-12"])
            app.receive({event: "changed", what: ["settings"]})
            app.receive({reply: sent[sent.length - 1].id, ok: true, settings: fixtures.hello.reply.settings, installed: true, revision: "2", problem: null})
            tryCompare(app, "firstDay", "2026-02-23")
            compare(new Set(sent.map(message => message.id)).size, sent.length)
        }
        function test_late_answers_are_dropped() {
            keyClick(Qt.Key_W)
            tryVerify(() => asked("range").length === 1)
            const old = asked("range")[0]
            keyClick(Qt.Key_Right)
            app.step(1)
            tryVerify(() => asked("range").length === 2)
            answer("range", {events: [find("Pick up parcel")]})
            compare(app.events.length, 1)
            app.receive(Object.assign({}, fixtures.range.reply, {reply: old.id, generation: old.generation, start: old.start, end: old.end}))
            compare(app.events.length, 1)
            compare(app.loaded.start, "2026-03-16")
        }
        function test_late_errors_are_dropped() {
            for (const name of ["settings", "calendars", "events"]) {
                app.receive({event: "changed", what: [name]})
                wait(1)
                app.receive({event: "changed", what: [name]})
                wait(1)
            }
            for (const name of ["settings", "calendars", "range"]) {
                compare(asked(name).length, 2, name)
                app.receive({reply: asked(name)[1].id, ok: false, code: "newer", message: "Newer " + name})
                compare(notices(), ["Newer " + name])
                app.receive({reply: asked(name)[0].id, ok: false, code: "older", message: "Older " + name})
                compare(notices(), ["Newer " + name])
            }
        }
        function test_late_settings_and_calendars_are_dropped() {
            const settings = first => ({ok: true, settings: {default_calendar: null, first_weekday: first, background_sync: true, reminders: true}, installed: true, revision: "2", problem: null})
            const calendars = name => ({ok: true, calendars: [Object.assign({}, fixtures.calendars.reply.calendars[0], {name: name})]})
            for (let round = 0; round < 2; round++) app.receive({event: "changed", what: ["settings", "calendars"]})
            const [oldSettings, newSettings] = asked("settings")
            const [oldCalendars, newCalendars] = asked("calendars")
            app.receive(Object.assign({reply: newSettings.id}, settings("sunday")))
            app.receive(Object.assign({reply: oldSettings.id}, settings("monday")))
            compare(app.firstDay, "2026-03-01")
            app.receive(Object.assign({reply: newCalendars.id}, calendars("New name")))
            app.receive(Object.assign({reply: oldCalendars.id}, calendars("Old name")))
            compare(app.calendars[0].name, "New name")
        }
        function test_range_needs_its_generation() {
            const before = app.events
            app.receive({event: "changed", what: ["events"]})
            wait(1)
            answer("range", {generation: asked("range")[0].generation - 1, events: []})
            verify(app.events === before)
        }
        function test_errors_end_with_their_cause() {
            const fail = () => {
                app.receive({event: "changed", what: ["events"]})
                wait(1)
                app.receive({reply: asked("range").pop().id, ok: false, code: "internal", message: "It failed."})
                compare(notices(), ["It failed."])
            }
            fail()
            app.receive({event: "changed", what: ["calendars"]})
            answer("calendars")
            compare(notices(), ["It failed."])
            app.receive({event: "changed", what: ["events"]})
            answer("range")
            compare(notices(), [])
            fail()
            app.disconnected()
            app.connected()
            answer("hello")
            compare(notices(), [])
        }
        function test_same_events_do_not_rebuild() {
            const more = part("more-2026-03-10")
            const before = app.events
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: JSON.parse(JSON.stringify(before))})
            verify(app.events === before)
            verify(part("more-2026-03-10") === more)
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: []})
            compare(app.events.length, 0)
        }
        function test_accounts_are_asked_one_at_a_time() {
            app.receive({event: "changed", what: ["accounts"]})
            app.receive({event: "changed", what: ["accounts"]})
            app.receive({event: "changed", what: ["accounts"]})
            compare(asked("accounts").length, 1)
            answer("accounts")
            compare(asked("accounts").length, 2)
            answer("accounts")
            compare(asked("accounts").length, 2)
        }

        function test_busy_accounts_are_asked_again() {
            app.receive({event: "changed", what: ["accounts"]})
            app.receive({reply: asked("accounts")[0].id, ok: false, code: "busy", message: "Try again in a moment."})
            compare(notices(), [])
            app.shown = true
            tryVerify(() => asked("accounts").length === 2, 5000)
            app.shown = Qt.binding(() => app.active)
            answer("accounts")
        }
        function test_days_to_read_again_keep_their_events() {
            const before = app.events.length
            app.receive({event: "changed", what: ["events"]})
            answer("range", {coverage: {complete: false, loading: false, read_at: "2026-03-09T08:30"}})
            compare(app.events.length, before)
            compare(notices(), ["May be out of date"])
        }

        function test_view_keys() {
            for (const [key, view] of [[Qt.Key_D, "day"], [Qt.Key_W, "week"], [Qt.Key_M, "month"]]) {
                keyClick(key)
                compare(app.view, view)
                tryVerify(() => part(view === "month" ? "month" : "time").activeFocus)
            }
            keyClick(Qt.Key_N)
            compare(app.page, "editor")
            keyClick(Qt.Key_Escape)
            compare(app.page, "calendar")
        }
        function test_another_view_starts_at_the_day() {
            keyClick(Qt.Key_W)
            tryVerify(() => part("time").activeFocus)
            keyClick(Qt.Key_Down)
            keyClick(Qt.Key_Down)
            compare(part("time").focusedEvent.title, "Quarter planning")
            for (const key of [Qt.Key_D, Qt.Key_W, Qt.Key_M, Qt.Key_D]) {
                keyClick(key)
                wait(20)
                verify(app.currentView.activeFocus)
                compare(app.currentView.focusedEvent, null)
            }
        }
        function test_arrows_and_today() {
            for (const key of [Qt.Key_Right, Qt.Key_Down, Qt.Key_Left, Qt.Key_Down, Qt.Key_Up]) keyClick(key)
            compare(app.cursor, "2026-03-17")
            for (let week = 0; week < 3; week++) keyClick(Qt.Key_Down)
            compare(app.cursor, "2026-04-07")
            tryVerify(() => asked("range").pop()?.start === "2026-03-30")
            keyClick(Qt.Key_T)
            compare(app.cursor, "2026-03-10")
            keyClick(Qt.Key_W)
            tryVerify(() => part("time").activeFocus)
            keyClick(Qt.Key_Left)
            keyClick(Qt.Key_Left)
            compare([app.cursor, app.firstDay], ["2026-03-08", "2026-03-02"])
        }
        function test_letters_are_text_while_typing() {
            typed.forceActiveFocus()
            for (const key of [Qt.Key_D, Qt.Key_W, Qt.Key_N, Qt.Key_Delete]) keyClick(key)
            compare([app.view, app.page, typed.text], ["month", "calendar", "dwn"])
            typed.clear()
        }
        function test_header_steps() {
            mouseClick(part("next"))
            compare(app.cursor, "2026-04-10")
            app.pick("2026-03-31")
            mouseClick(part("previous"))
            compare(app.cursor, "2026-02-28")
            mouseClick(part("today"))
            compare(app.cursor, "2026-03-10")
            verify(part("month").activeFocus)
        }
        function test_escape_goes_back_and_then_hides() {
            keyClick(Qt.Key_Return)
            compare(app.view, "day")
            tryVerify(() => part("time").activeFocus)
            keyClick(Qt.Key_Down)
            keyClick(Qt.Key_Return)
            compare([app.page, app.opened.title], ["event", "Birthday Tim"])
            tryVerify(() => part("event").activeFocus)
            keyClick(Qt.Key_Escape)
            compare([app.page, app.view], ["calendar", "day"])
            tryCompare(app, "opened", null)
            keyClick(Qt.Key_Escape)
            compare([app.view, dismissed.count], ["month", 0])
            keyClick(Qt.Key_Escape)
            compare(dismissed.count, 1)
        }
        function test_escape_from_a_day_of_the_week() {
            keyClick(Qt.Key_W)
            tryVerify(() => part("time").activeFocus)
            keyClick(Qt.Key_Return)
            compare(app.view, "day")
            keyClick(Qt.Key_Escape)
            compare([app.view, dismissed.count], ["week", 0])
            keyClick(Qt.Key_Escape)
            compare(dismissed.count, 1)
            keyClick(Qt.Key_D)
            keyClick(Qt.Key_Escape)
            compare(dismissed.count, 2)
        }
        function test_more_opens_the_day() {
            mouseClick(part("more-2026-03-10"))
            compare([app.view, app.cursor], ["day", "2026-03-10"])
        }
        function test_delete_key() {
            keyClick(Qt.Key_Delete)
            compare(app.page, "calendar")
            app.openEvent(find("Interview"))
            keyClick(Qt.Key_Delete)
            compare(part("event").asking, "")
            app.openEvent(find("Birthday Tim"))
            keyClick(Qt.Key_Delete)
            compare([part("event").asking, asked("delete_event").length], ["delete", 0])
        }
        function test_open_event_follows_changes() {
            app.openEvent(find("Birthday Tim"))
            const renamed = app.events.map(event => event.title === "Birthday Tim" ? Object.assign({}, event, {title: "Party"}) : event)
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: renamed})
            compare(app.opened.title, "Party")
            // It moved to another month.
            const key = app.opened.key
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: []})
            const request = asked("event").pop()
            compare([request.key, request.calendar], [key, app.opened.calendar])
            answer("event", {event: Object.assign({}, app.opened, {title: "Far away"})})
            compare([app.page, app.opened.title], ["event", "Far away"])
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: []})
            answer("event", {ok: false, code: "account_inactive", message: "The account or calendar of this event is not available."})
            compare([app.page, notices()], ["event", ["The account or calendar of this event is not available."]])
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: []})
            answer("event", {ok: false, code: "not_found", message: "This event no longer exists."})
            compare(app.page, "calendar")
            compare(notices(), ["This event was deleted or moved to a date far away."])
        }
        function test_same_events_are_shown_once() {
            const shown = () => part("month").events.map(event => event.key)
            const first = find("Birthday Tim")
            const other = app.calendars.find(each => each.account !== first.account)
            const copy = Object.assign({}, first, {key: "copy", calendar: other.calendar, account: other.account, color: other.color})
            const all = app.events.concat([copy])
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: all, same: [[first.key, "copy"]]})
            compare([shown().includes(first.key), shown().includes("copy")], [true, false])
            app.openEvent(first)
            wait(20)
            verify(part("copy-0").text.startsWith(other.name), part("copy-0").text)
            mouseClick(part("copy-0"))
            compare([app.page, app.opened.key], ["event", "copy"])
            // The event is sent as the helper gave it.
            compare(app.opened, copy)
            wait(20)
            mouseClick(part("copy-0"))
            compare(app.opened.key, first.key)
            // Only the groups changed.
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: all, same: []})
            verify(shown().includes("copy"))
            compare(part("event").copies, [])
        }
        function test_open_in_browser() {
            app.openEvent(find("Birthday Tim"))
            wait(20)
            mouseClick(part("browser"))
            compare(asked("open_link")[0].key, find("Birthday Tim").key)
            app.receive({reply: asked("open_link")[0].id, ok: false, code: "missing_program", message: "Install xdg-utils."})
            compare(notices(), ["Install xdg-utils."])
        }

        function test_status_line() {
            verify(!part("status").visible || part("signIn").visible)
            status({})
            compare(notices().slice(1), ["2 conflicts", "1 not sent", "1 on hold", "3 waiting"])
            verify(notices()[0].startsWith("Offline, as of ") && notices()[0].endsWith(" 08:30"))
            compare(part("signIn").text, "Sign in to club@example.com")
            mouseClick(part("signIn"))
            compare(app.page, "accounts")
            verify(!part("signIn").visible)
            for (const text of ["2 conflicts", "1 not sent", "1 on hold"]) {
                app.show("month")
                wait(20)
                mouseClick(part("leads-" + text))
                compare(app.page, "accounts", text)
            }
            app.show("month")
            status({offline: false, waiting: 0, held: 0, failed: 0, conflicts: 0, sign_in: []})
            verify(!part("status").visible)
        }
        function test_status_line_fits_the_smallest_window() {
            stage.width = 680
            app.receive({event: "changed", what: ["events"]})
            answer("range", {coverage: {complete: false, loading: false, read_at: null}})
            status({waiting: 1234, held: 1234, failed: 1234, conflicts: 1234})
            wait(50)
            compare(notices().length, 6)
            verify(app.shownNotices.some(each => each.text === notices()[0]) && notices()[0].endsWith("08:30"))
            const row = part("status")
            const items = Array.from(row.children).filter(each => each.visible && each.width > 0)
            for (const item of items) {
                verify(item.mapToItem(app, item.width, 0).x <= 680 - app.theme.inset + 1, item.text)
                verify(!item.truncated, item.text)
            }
            stage.width = 860
        }
        function test_days_being_read_again_are_loading_and_not_out_of_date() {
            const before = app.events.length
            app.receive({event: "changed", what: ["events"]})
            answer("range", {coverage: {complete: false, loading: true, read_at: "2026-03-09T08:30"}})
            tryVerify(() => notices().length > 0, 2000)
            compare(notices(), ["Loading…"])
            compare(app.events.length, before)
        }
        function test_a_new_account_is_read_once() {
            const accounts = changes => ({accounts: [fixtures.accounts.reply.accounts[0],
                Object.assign({}, fixtures.accounts.reply.accounts[1], {synced_at: null, edits: []}, changes)]})
            const news = changes => {
                app.receive({event: "changed", what: ["accounts"]})
                answer("accounts", accounts(changes))
            }
            const started = value => app.receive({reply: asked("sync").pop().id, ok: true, started: value})
            status({syncing: false, synced_at: "2026-03-10T10:19"})
            app.active = true
            news({state: "off"})
            compare(asked("sync").length, 0)
            news({})
            compare(asked("sync").length, 1)
            // Before the reply, and right after a refusal, nothing asks again.
            status({syncing: false, synced_at: "2026-03-10T10:19", waiting: 7})
            compare(asked("sync").length, 1)
            started(false)
            status({syncing: false, synced_at: "2026-03-10T10:19", waiting: 8})
            news({})
            compare(asked("sync").length, 1)
            // Another process was reading and may have missed the account.
            tryVerify(() => asked("sync").length === 2, 5000)
            started(true)
            status({syncing: true, synced_at: "2026-03-10T10:19"})
            news({})
            status({syncing: false, synced_at: "2026-03-10T10:19"})
            news({problem: {code: "offline", message: "No connection."}})
            news({})
            compare(asked("sync").length, 2)
        }
        function test_loading_appears_late() {
            app.pick("2026-06-10")
            tryVerify(() => asked("range").length === 1)
            compare(notices(), [])
            tryVerify(() => notices().includes("Loading…"), 2000)
            answer("range")
            compare(notices(), [])
            app.receive({event: "changed", what: ["events"]})
            answer("range", {coverage: {complete: false, loading: false, read_at: null}})
            compare(notices(), ["May be out of date"])
        }
        function test_helper_stops_and_returns() {
            app.disconnected()
            compare(notices().length, 1)
            verify(app.events.length > 0)
            app.connected()
            answer("hello")
            compare(notices(), [])
            tryVerify(() => asked("range").length === 1)
        }
        function test_all_accounts_switched_off() {
            app.receive({event: "changed", what: ["events", "accounts"]})
            answer("range", {events: []})
            answer("accounts", {accounts: [Object.assign({}, fixtures.accounts.reply.accounts[0], {state: "off", edits: []})]})
            verify(part("allOff").visible && !part("month").visible)
            wait(20)
            mouseClick(part("accounts"))
            compare(app.page, "accounts")
        }

        function test_becoming_active_reads_again() {
            status({synced_at: "2026-03-10T10:19"})
            app.active = true
            compare(asked("sync").length, 0)
            app.active = false
            now = new Date(2026, 2, 10, 10, 25)
            app.active = true
            compare(asked("sync").length, 1)
            app.active = false
            app.active = true
            compare(asked("sync").length, 1)
        }
        function test_midnight_moves_the_picked_day() {
            now = new Date(2026, 2, 11, 0, 0)
            app.tick()
            compare([app.today, app.cursor, app.minute], ["2026-03-11", "2026-03-11", 0])
            app.pick("2026-03-20")
            now = new Date(2026, 2, 12, 0, 0)
            app.tick()
            compare([app.today, app.cursor], ["2026-03-12", "2026-03-20"])
        }
        function test_midnight_keeps_the_current_time_in_sight() {
            const hours = part("hours")
            const label = part("nowLabel")
            const seen = () => {
                const y = label.mapToItem(hours, 0, 0).y
                return y >= 0 && y + label.height <= hours.height
            }
            for (const view of ["day", "week"]) {
                now = new Date(2026, 2, 10, 23, 59)
                app.pick("2026-03-10")
                app.tick()
                app.pick(app.today)
                app.show(view)
                wait(20)
                part("time").showWorkday()
                verify(seen(), view + " before")
                now = new Date(2026, 2, 11, 0, 0)
                app.tick()
                verify(seen(), view + " after")
            }
            // A view that was scrolled elsewhere stays there.
            now = new Date(2026, 2, 11, 23, 59)
            app.tick()
            hours.contentY = 200
            now = new Date(2026, 2, 12, 0, 0)
            app.tick()
            compare(hours.contentY, 200)
        }
        function test_header_has_names_and_keyboard_focus() {
            for (const name of ["previous", "today", "next", "add", "refresh", "settings", "close"]) {
                const button = part(name)
                verify(/[a-z]{3}/i.test(button.Accessible.name), name)
                button.forceActiveFocus(Qt.TabFocusReason)
                verify(button.visualFocus, name)
            }
            part("next").forceActiveFocus(Qt.TabFocusReason)
            keyClick(Qt.Key_Return)
            compare([app.cursor, app.view], ["2026-04-10", "month"])
        }
    }
}
