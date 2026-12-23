import QtQuick
import QtTest
import "../quickshell/calendar"

Item {
    id: stage
    width: 680
    height: 500
    App {
        id: app
        anchors.fill: parent
        active: false
        shown: true
        clock: () => new Date(2026, 2, 10, 10, 20)
        onRequest: message => checks.sent.push(message)
    }

    TestCase {
        id: checks
        name: "Accounts"
        when: windowShown
        property var sent: []
        property var fixtures: ({accounts: {reply: {accounts: []}}})
        readonly property var known: fixtures.accounts.reply.accounts
        readonly property string failedEdit: "44444444444444444444444444444444"
        readonly property string leftEdit: "77777777777777777777777777777777"
        SignalSpy { id: dismissed; target: app; signalName: "dismiss" }

        function initTestCase() {
            for (const name of ["hello", "range", "accounts", "calendars", "settings", "save_settings", "error_settings_changed",
                                "set_account_enabled", "set_calendar_visible", "open_accounts", "install", "error_missing_program",
                                "discard_edit", "send_edits", "push_status"]) {
                const request = new XMLHttpRequest()
                request.open("GET", Qt.resolvedUrl("fixtures/protocol/" + name + ".json"), false)
                request.send()
                verify(request.responseText, "Set QML_XHR_ALLOW_FILE_READ=1")
                fixtures[name] = JSON.parse(request.responseText)
            }
            fixturesChanged()
        }
        function init() {
            app.disconnected()
            app.shown = true
            app.firstRun = false
            app.accountSeen = false
            app.show("month")
            wait(5)
            dismissed.clear()
        }
        // Start the helper, which knows these accounts.
        function start(accounts) {
            sent = []
            app.connected()
            answer("hello")
            answer("calendars")
            answer("accounts", {accounts: accounts})
            answer("range", accounts.length ? {} : {events: []})
            wait(20)
        }
        function settings(accounts) {
            start(accounts ?? known)
            app.openAccounts()
            wait(20)
            answer("accounts", {accounts: accounts ?? known})
            wait(20)
        }
        function asked(name) { return sent.filter(message => message.request === name) }
        function answer(name, changes, fixture) {
            if (name === "range") wait(1)
            const request = asked(name).pop()
            verify(request, "no request " + name)
            const more = name === "range" ? {start: request.start, end: request.end, generation: request.generation} : {}
            app.receive(Object.assign({}, fixtures[fixture ?? name].reply, {reply: request.id}, more, changes))
        }
        function part(name) { return findChild(app, name) }
        function shown(name) { return !!part(name)?.visible }
        // Press with the keyboard, which also has to bring the button into sight.
        function press(name) {
            const item = part(name)
            verify(item && item.visible, name)
            item.forceActiveFocus(Qt.TabFocusReason)
            const top = item.mapToItem(app, 0, 0).y
            verify(top >= 0 && top + item.height <= app.height, name + " is out of sight")
            keyClick(Qt.Key_Space)
        }
        function same(request, name) {
            const expected = fixtures[name].request
            for (const field in expected) if (field !== "id") compare(request[field], expected[field], field)
        }
        function plain(index, changes) {
            return Object.assign({}, known[0], {account: "a" + index, label: "user" + index + "@example.com", edits: []}, changes)
        }
        function many(count) { return Array.from({length: count}, (_, index) => plain(index)) }

        function test_first_run() {
            start([])
            compare(app.page, "accounts")
            verify(shown("welcome") && shown("add-account") && !shown("continue") && !shown("settingsList") && !shown("back"))
            for (const key of [Qt.Key_D, Qt.Key_N, Qt.Key_Delete]) keyClick(key)
            compare(app.page, "accounts")
            press("add-account")
            compare(asked("open_accounts").length, 1)
            // The first account appears by itself, and so does the next one.
            for (const count of [1, 5]) {
                tryVerify(() => app.accountsAsked, 5000)
                answer("accounts", {accounts: many(count)})
                wait(20)
                for (let index = 0; index < count; index++) verify(shown("account-a" + index))
                verify(shown("welcome") && shown("add-account") && shown("continue"))
            }
            press("continue")
            compare(app.page, "calendar")
            app.openAccounts()
            verify(!shown("welcome") && shown("settingsList") && shown("back"))
        }
        function test_install_on_the_first_run() {
            start([])
            verify(!shown("welcome-install-button"))
            app.askAccounts()
            answer("accounts", {accounts: many(1)})
            wait(20)
            press("welcome-install-button")
            // A second press while it runs asks nothing.
            verify(!part("welcome-install-button").enabled)
            app.install()
            compare(asked("install").length, 1)
            answer("install", {ok: false, code: "install_failed", message: "No space left."})
            compare(part("welcome-install-problem").text, "No space left.")
            verify(part("welcome-install-button").enabled && !app.notices.length)
            press("welcome-install-button")
            verify(!shown("welcome-install-problem"))
            answer("install")
            wait(20)
            verify(part("welcome-install-text").text.startsWith("Installed.") && !shown("welcome-install-button"))
            press("continue")
            app.openAccounts()
            wait(20)
            verify(!shown("notInstalled"))
        }
        function test_install_in_the_settings() {
            settings()
            press("install-button")
            // The helper stopped, so it can be tried again.
            app.disconnected()
            app.connected()
            answer("hello")
            wait(20)
            press("install-button")
            answer("install", {problem: {code: "background_off", message: "The timer is not running."}})
            wait(20)
            verify(part("install-text").text.startsWith("Installed."))
            compare(part("install-problem").text, "The timer is not running.")
        }
        function test_escape_on_the_first_run_hides_the_window() {
            start([])
            keyClick(Qt.Key_Escape)
            compare([app.page, dismissed.count], ["accounts", 1])
        }
        function test_removing_the_last_account_is_no_first_run() {
            start(many(1))
            app.askAccounts()
            answer("accounts", {accounts: []})
            app.askRange()
            answer("range", {events: []})
            wait(20)
            compare(app.page, "calendar")
            verify(shown("allOff"))
            compare(part("allOffTitle").text, "No account")
            press("accounts")
            verify(!shown("welcome") && shown("settingsList") && shown("back"))
        }
        function test_known_accounts_skip_the_first_run() {
            start(many(1))
            compare(app.page, "calendar")
        }
        function test_unreachable_online_accounts() {
            start([])
            app.askAccounts()
            answer("accounts", {accounts: [], goa_problem: {code: "goa_unavailable", message: "No answer."}})
            compare(part("goaProblem").text, "No answer.")
        }
        function test_missing_program() {
            settings()
            press("add-account")
            answer("open_accounts", {}, "error_missing_program")
            compare(part("addProblem").text, fixtures.error_missing_program.reply.message)
            press("add-account")
            verify(!shown("addProblem"))
        }

        function test_check_runs_only_in_sight_and_one_at_a_time() {
            settings()
            const count = () => asked("accounts").length
            const first = count()
            tryVerify(() => count() === first + 1, 5000)
            wait(3500)
            compare(count(), first + 1) // the last one has no reply yet
            answer("accounts")
            app.shown = false
            wait(3500)
            compare(count(), first + 1)
            app.shown = true
            compare(count(), first + 2)
            answer("accounts")
            app.show("month")
            wait(3500)
            compare(count(), first + 2)
        }
        function test_busy_accounts_wait_while_the_window_is_hidden() {
            settings()
            app.askAccounts()
            answer("accounts", {ok: false, code: "busy", message: "Busy."})
            const count = asked("accounts").length
            app.shown = false
            wait(3500)
            compare(asked("accounts").length, count)
            app.show("month")
            app.shown = true
            tryVerify(() => asked("accounts").length === count + 1, 5000)
        }
        function test_same_answer_keeps_the_focus() {
            settings()
            const button = part("switch-" + known[1].account)
            button.forceActiveFocus(Qt.TabFocusReason)
            for (const list of [known, known.map(each => Object.assign({}, each, {synced_at: "2026-03-10T10:19"}))]) {
                app.askAccounts()
                answer("accounts", {accounts: list})
                wait(10)
                verify(button.activeFocus)
            }
            // An open list of calendars must not start again either.
            const before = app.accounts
            app.askAccounts()
            answer("accounts", {accounts: JSON.parse(JSON.stringify(before))})
            verify(app.accounts === before)
        }

        function test_states_data() {
            return [
                {tag: "reading", changes: {synced_at: null}, syncing: true, text: "reading…"},
                {tag: "not read", changes: {synced_at: null}, text: "not read yet"},
                {tag: "up to date", changes: {synced_at: "2026-03-10T10:19"}, text: "up to date, 10:19"},
                {tag: "sign-in", changes: {attention: true}, text: "needs a new sign-in", button: "Sign in again"},
                {tag: "offline", changes: {synced_at: "2026-03-10T09:00", problem: {code: "offline", message: "No connection."}}, text: "offline, as of 09:00"},
                {tag: "refused", changes: {synced_at: null, problem: {code: "no_access", message: "The provider refused access."}}, text: "The provider refused access."},
                {tag: "off here", changes: {state: "off"}, text: "switched off here"},
                {tag: "off there", changes: {state: "off_in_goa"}, text: "calendar switched off in Online Accounts", button: "Open Online Accounts"},
                {tag: "removed", changes: {state: "removed", edits: known[3].edits}, text: "removed from Online Accounts, 1 change left"}
            ]
        }
        function test_states(data) {
            settings([plain(0, data.changes)])
            app.receive(Object.assign({}, fixtures.push_status.push, {syncing: !!data.syncing}))
            compare(part("state-a0").text, "Microsoft, " + data.text)
            compare(shown("online-a0"), !!data.button)
            compare(shown("switch-a0"), data.changes.state !== "removed")
            compare(part("switch-a0").checked, data.changes.state !== "off")
            if (!data.button) return
            compare(part("online-a0").text, data.button)
            press("online-a0")
            compare(asked("open_accounts").length, 1)
        }

        function test_switching_an_account_off_and_on() {
            settings()
            const work = known[0].account
            verify(shown("show-" + fixtures.calendars.reply.calendars[0].calendar))
            press("switch-" + work)
            compare([asked("set_account_enabled")[0].account, asked("set_account_enabled")[0].enabled], [work, false])
            // It stays off on screen until the accounts are read again.
            verify(!part("switch-" + work).checked)
            answer("set_account_enabled")
            verify(!part("switch-" + work).checked)
            app.receive({event: "changed", what: ["accounts"]})
            answer("accounts", {accounts: known.map((each, index) => index ? each : Object.assign({}, each, {state: "off"}))})
            compare(app.wishes, {})
            verify(!part("switch-" + work).checked && !shown("show-" + fixtures.calendars.reply.calendars[0].calendar))
            // Its waiting edits are still there, but cannot be sent.
            verify(shown("edit-" + failedEdit) && shown("discard-" + failedEdit) && !shown("send-" + failedEdit))
            press("switch-" + work)
            compare(asked("set_account_enabled")[1].enabled, true)
        }
        function test_switching_off_lists_the_waiting_edits() {
            const home = known[1]
            settings()
            verify(!shown("edit-" + home.edits[0].edit.operation_id))
            app.askAccounts()
            answer("accounts", {accounts: [known[0], Object.assign({}, home, {state: "off"})]})
            wait(10)
            for (const event of home.edits) verify(shown("discard-" + event.edit.operation_id), event.title)
        }
        function test_switch_that_failed_comes_back() {
            settings()
            const work = known[0].account
            press("switch-" + work)
            answer("set_account_enabled", {ok: false, code: "busy", message: "Try again in a moment."})
            verify(part("switch-" + work).checked)
            compare(app.notices[0].text, "Try again in a moment.")
        }
        function test_calendars() {
            settings()
            const request = fixtures.set_calendar_visible.request
            press("show-" + request.calendar)
            same(asked("set_calendar_visible")[0], "set_calendar_visible")
            verify(!part("show-" + request.calendar).checked)
            const club = fixtures.calendars.reply.calendars[3]
            compare(part("show-" + club.calendar).text, "Matches  (read only)")
        }

        function test_edits_that_need_the_user() {
            settings()
            const held = known.map((each, index) => index !== 1 ? each : Object.assign({}, each, {edits: each.edits.map((event, place) =>
                place ? event : Object.assign({}, event, {edit: Object.assign({}, event.edit, {state: "held"})}))}))
            app.askAccounts()
            answer("accounts", {accounts: held})
            wait(10)
            const [create, update] = known[1].edits.map(event => event.edit.operation_id)
            verify(shown("send-" + create) && shown("discard-" + create) && !shown("edit-" + update))
            verify(shown("discard-" + leftEdit) && !shown("send-" + leftEdit))
            press("send-" + failedEdit)
            compare(asked("send_edits")[0].operation_ids, [failedEdit])
            press("settle-55555555555555555555555555555555")
            compare([app.page, app.opened.title], ["event", "Workshop with Bern"])
            keyClick(Qt.Key_Escape)
            compare(app.page, "accounts")
        }
        function test_discard_asks_and_keeps_its_edit() {
            settings()
            press("discard-" + failedEdit)
            compare(asked("discard_edit").length, 0)
            verify(!shown("send-" + failedEdit))
            keyClick(Qt.Key_Escape)
            compare([app.page, shown("send-" + failedEdit)], ["accounts", true])
            // The list moves while the question is open.
            press("discard-" + leftEdit)
            verify(shown("send-" + failedEdit))
            app.askAccounts()
            answer("accounts", {accounts: [Object.assign({}, known[0], {edits: []})].concat(known.slice(1))})
            wait(20)
            const question = part("ask-" + leftEdit)
            verify(question.visible)
            mouseClick(findChild(question, "answer-discard"))
            compare(asked("discard_edit").map(each => each.operation_id), [leftEdit])
        }

        function test_discard_names_the_whole_series() {
            const edits = known[0].edits.map(each => each.edit.operation_id !== failedEdit ? each
                : Object.assign({}, each, {edit: Object.assign({}, each.edit, {scope: "series"})}))
            settings([Object.assign({}, known[0], {edits: edits})])
            press("discard-" + failedEdit)
            compare(findChild(part("ask-" + failedEdit), "question").text, "Throw this change to the whole series away?")
        }
        function test_settings_are_saved_at_once() {
            settings()
            press("background-sync")
            verify(!part("background-sync").checked)
            const first = asked("save_settings")[0]
            compare([first.settings.background_sync, first.settings.first_weekday, first.revision], [false, "monday", fixtures.hello.reply.revision])
            // The next one waits for the revision of the first one.
            part("first-weekday").chosen("sunday")
            part("default-calendar").chosen(fixtures.calendars.reply.calendars[1].calendar)
            compare(asked("save_settings").length, 1)
            answer("save_settings", {settings: first.settings, revision: "r1"})
            compare([asked("save_settings")[1].settings.background_sync, asked("save_settings")[1].settings.first_weekday, asked("save_settings")[1].revision], [false, "sunday", "r1"])
            answer("save_settings", {settings: asked("save_settings")[1].settings, revision: "r2"})
            const last = asked("save_settings")[2]
            for (const name of ["default_calendar", "first_weekday", "background_sync"]) compare(last.settings[name], fixtures.save_settings.request.settings[name], name)
            answer("save_settings")
            compare(part("default-calendar").displayText, "Home  /  anna@example.com")
            compare(asked("save_settings").length, 3)
        }
        function test_settings_wait_for_the_helper() {
            settings()
            app.disconnected()
            app.connected()
            const button = part("background-sync")
            for (const each of ["background-sync", "reminders", "first-weekday", "default-calendar"]) verify(!part(each).enabled, each)
            mouseClick(button)
            answer("hello")
            verify(button.enabled)
            press("reminders")
            compare(asked("save_settings").map(each => [each.settings.background_sync, each.settings.reminders]), [[true, false]])
        }
        function test_switch_without_the_helper_changes_nothing() {
            settings()
            app.disconnected()
            press("switch-" + known[0].account)
            compare(app.wishes, {})
        }
        function test_opening_the_page_reads_the_settings() {
            start(known)
            app.openAccounts()
            wait(20)
            answer("settings", {settings: Object.assign({}, fixtures.settings.reply.settings, {first_weekday: "sunday"}), revision: "hand"})
            compare(part("first-weekday").value, "sunday")
        }
        function test_setting_that_was_not_saved() {
            settings()
            press("background-sync")
            answer("save_settings", {ok: false, code: "busy", message: "The calendar is busy."})
            verify(part("background-sync").checked)
            compare(part("problem-background_sync").text, "The calendar is busy.")
            const problem = part("problem-background_sync")
            tryVerify(() => problem.mapToItem(part("accountsBody"), 0, problem.height).y <= part("accountsBody").height)
            press("background-sync")
            verify(!problem.visible)
            // The file was changed by hand: its current values are read.
            answer("save_settings", {}, "error_settings_changed")
            verify(problem.visible)
            answer("settings", {settings: {default_calendar: null, first_weekday: "sunday", background_sync: true, reminders: true}, installed: true, revision: "hand"})
            compare(part("first-weekday").value, "sunday")
            press("background-sync")
            compare([asked("save_settings").pop().revision, asked("save_settings").pop().settings.first_weekday], ["hand", "sunday"])
        }
        function test_saved_setting_with_a_timer_that_did_not_follow() {
            settings()
            verify(shown("notInstalled"))
            press("background-sync")
            const saved = asked("save_settings")[0].settings
            answer("save_settings", {settings: saved, installed: true, problem: {code: "timer_failed", message: "The timer did not follow."}})
            verify(!part("background-sync").checked && !shown("notInstalled"))
            compare(part("problem-background_sync").text, "The timer did not follow.")
            press("reminders")
            const next = asked("save_settings")[1].settings
            compare([next.reminders, next.background_sync], [false, false])
        }
        function test_many_accounts_scroll() {
            settings(many(12))
            const body = part("accountsBody")
            verify(body.contentHeight > body.height)
            press("background-sync")
            verify(body.contentY > 0)
            app.show("month")
            wait(20)
            app.openAccounts()
            wait(20)
            compare([body.activeFocus, body.contentY], [true, 0])
        }
    }
}
