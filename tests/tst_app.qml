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
        SignalSpy { id: added; target: app; signalName: "addRequested" }
        SignalSpy { id: deleted; target: app; signalName: "deleteRequested" }
        SignalSpy { id: accountsPage; target: app; signalName: "accountsRequested" }

        function initTestCase() {
            for (const name of ["hello", "range", "accounts", "calendars", "push_status"]) {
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
            for (const spy of [dismissed, added, deleted, accountsPage]) spy.clear()
        }
        function asked(name) { return sent.filter(message => message.request === name) }
        // Answer the newest request of this name with its fixture.
        function answer(name, changes) {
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
            answer("hello", {settings: {default_calendar: null, first_weekday: "sunday", background_sync: true}})
            tryCompare(app, "firstDay", "2026-03-01")
            answer("range")
            answer("calendars")
            answer("accounts")
            const range = asked("range").pop()
            compare([range.start, range.end], ["2026-03-01", "2026-04-12"])
            app.receive({event: "changed", what: ["settings"]})
            app.receive({reply: sent[sent.length - 1].id, ok: true, settings: fixtures.hello.reply.settings, problem: null})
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
            tryVerify(() => asked("accounts").length === 2, 5000)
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
            compare(added.signalArguments[0][0], "2026-03-10")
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
            compare([app.view, added.count, typed.text], ["month", 0, "dwn"])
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
        function test_more_opens_the_day() {
            mouseClick(part("more-2026-03-10"))
            compare([app.view, app.cursor], ["day", "2026-03-10"])
        }
        function test_delete_key() {
            keyClick(Qt.Key_Delete)
            compare(deleted.count, 0)
            app.openEvent(find("Interview"))
            keyClick(Qt.Key_Delete)
            compare(deleted.count, 0)
            app.openEvent(find("Birthday Tim"))
            keyClick(Qt.Key_Delete)
            compare(deleted.signalArguments[0][0].title, "Birthday Tim")
        }
        function test_open_event_follows_changes() {
            app.openEvent(find("Birthday Tim"))
            const renamed = app.events.map(event => event.title === "Birthday Tim" ? Object.assign({}, event, {title: "Party"}) : event)
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: renamed})
            compare(app.opened.title, "Party")
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: []})
            compare(app.page, "calendar")
            compare(notices(), ["The event was moved or removed."])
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
            compare(notices().slice(1), ["3 waiting", "1 on hold", "1 not sent", "2 conflicts"])
            verify(notices()[0].startsWith("Offline, as of ") && notices()[0].endsWith(" 08:30"))
            compare(part("signIn").text, "Sign in to club@example.com")
            mouseClick(part("signIn"))
            compare(accountsPage.count, 1)
            status({offline: false, waiting: 0, held: 0, failed: 0, conflicts: 0, sign_in: []})
            verify(!part("status").visible)
        }
        function test_status_line_fits_the_smallest_window() {
            stage.width = 680
            status({})
            wait(50)
            const row = part("status")
            const items = Array.from(row.children).filter(each => each.visible && each.width > 0)
            for (const item of items) {
                verify(item.x + item.width <= row.width + 1)
                verify(!item.truncated, item.text)
            }
            stage.width = 860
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
            compare(asked("range").length, 1)
        }
        function test_welcome_without_accounts() {
            app.receive({event: "changed", what: ["events", "accounts"]})
            answer("range", {events: []})
            answer("accounts", {accounts: []})
            verify(part("welcome").visible && !part("month").visible)
            compare(app.welcome.title, "Welcome")
            mouseClick(part("accounts"))
            compare(accountsPage.count, 1)
            app.receive({event: "changed", what: ["accounts"]})
            answer("accounts", {accounts: [], goa_problem: {code: "goa_unavailable", message: "No answer."}})
            compare(app.welcome.text, "No answer.")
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
