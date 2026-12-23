import QtQuick
import QtTest
import "../quickshell/calendar"

Item {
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
        name: "Conflict"
        when: windowShown
        property var sent: []
        property var fixtures: ({})

        function initTestCase() {
            for (const name of ["hello", "range", "accounts", "calendars", "load_series", "event", "resolve_conflict",
                                "resolve_conflict_create_again", "discard_edit", "send_edits", "delete_event"]) {
                const request = new XMLHttpRequest()
                request.open("GET", Qt.resolvedUrl("fixtures/protocol/" + name + ".json"), false)
                request.send()
                verify(request.responseText, "Set QML_XHR_ALLOW_FILE_READ=1")
                fixtures[name] = JSON.parse(request.responseText)
            }
        }
        function init() {
            app.disconnected()
            app.page = "calendar"
            app.show("month")
            app.pick("2026-03-10")
            wait(5)
            sent = []
            app.connected()
            for (const name of ["hello", "calendars", "accounts", "range"]) answer(name)
        }
        function asked(name) { return sent.filter(message => message.request === name) }
        function answer(name, changes) {
            if (name === "range") wait(1)
            const request = asked(name).pop()
            verify(request, "no request " + name)
            const more = name === "range" ? {start: request.start, end: request.end, generation: request.generation} : {}
            app.receive(Object.assign({}, fixtures[name].reply, {reply: request.id}, more, changes))
        }
        function part(name) { return findChild(app, name) }
        function find(title) { return app.events.find(event => event.title === title) }
        function shown(name) { return !!part(name)?.visible }
        // Read the days again, with another state of one event.
        function change(title, change) {
            const events = JSON.parse(JSON.stringify(app.events))
            change(events.find(each => each.title === title))
            app.receive({event: "changed", what: ["events"]})
            answer("range", {events: events})
        }
        function open(title) {
            app.openEvent(find(title))
            wait(20)
        }
        function click(name) {
            wait(20)
            verify(shown(name), name)
            mouseClick(part(name))
        }
        function same(request, name) {
            const wanted = fixtures[name].request
            for (const field in wanted) if (!["id", "request", "new_operation_id"].includes(field)) compare(request[field], wanted[field], field)
        }

        function test_both_versions_with_marks() {
            open("Workshop with Bern")
            compare([part("mine-title").text, part("theirs-title").text], ["Workshop with Bern", "Workshop day"])
            compare([part("mine-where").text, part("theirs-where").text], ["Room 7", "Room 6"])
            const marked = ["title", "when", "where", "reminder"].filter(name => part("version-" + name).marked)
            compare(marked, ["title", "where"])
            compare(part("mine-title").textFormat, Text.PlainText)
            verify(!part("version-notes") && !shown("fact-where") && !shown("edit-button") && !shown("discard"))
        }
        function test_only_own_changes_are_yours() {
            change("Workshop with Bern", event => {
                event.edit.changed = ["title"]
                event.edit.theirs.start_time = "12:00"
            })
            open("Workshop with Bern")
            // Keep mine would send the title only.
            compare([part("mine-where").text, part("version-where").marked], ["Room 6", false])
            verify(part("mine-when").text.includes("12:00") && !part("version-when").marked)
            change("Workshop with Bern", event => event.edit.changed = ["title", "times", "reminders"])
            wait(20)
            verify(part("mine-when").text.includes("10:00") && part("version-when").marked)
        }
        function test_keep_mine() {
            open("Workshop with Bern")
            click("choice-keep_mine")
            same(asked("resolve_conflict")[0], "resolve_conflict")
            compare(asked("resolve_conflict")[0].new_operation_id, null)
            answer("resolve_conflict")
            change("Workshop with Bern", event => Object.assign(event.edit, {state: "waiting", theirs: null, choices: []}))
            compare(app.page, "event")
            verify(!part("version-title") && shown("fact-where") && !shown("choice-keep_mine"))
        }
        function test_changed_again_shows_the_next_version() {
            open("Workshop with Bern")
            click("choice-keep_theirs")
            compare(asked("resolve_conflict")[0].choice, "keep_theirs")
            answer("resolve_conflict", {ok: false, code: "changed_again", message: "The event changed again."})
            compare(app.notices[0].text, "The event changed again.")
            change("Workshop with Bern", event => Object.assign(event.edit.theirs, {version: "3", title: "Workshop week"}))
            wait(20)
            compare(part("theirs-title").text, "Workshop week")
            click("choice-keep_theirs")
            compare(asked("resolve_conflict")[1].shown_version, "3")
        }
        function test_guests_are_named_before_the_choice_data() {
            return [
                {tag: "keep mine", guests: 3, text: "3 guests will be notified."},
                {tag: "delete anyway", guests: 1, edit: {operation: "delete", changed: [], choices: ["delete_anyway", "keep_theirs"]}, provider: "google", text: "1 guest will be notified."},
                {tag: "nobody", guests: 0, text: ""},
                {tag: "unknown", text: ""},
                {tag: "only reminders at Google", guests: 3, edit: {changed: ["reminders"]}, provider: "google", text: ""},
                {tag: "only reminders at Microsoft", guests: 3, edit: {changed: ["reminders"]}, text: "3 guests will be notified."},
                {tag: "reminders and more at Google", guests: 3, edit: {changed: ["reminders", "title"]}, provider: "google", text: "3 guests will be notified."}
            ]
        }
        function test_guests_are_named_before_the_choice(data) {
            const google = fixtures.accounts.reply.accounts.find(each => each.provider === "google").account
            change("Workshop with Bern", event => {
                if (data.provider) event.account = google
                Object.assign(event.edit, data.edit)
                Object.assign(event.edit.theirs, {guests: data.guests})
            })
            open("Workshop with Bern")
            compare(part("conflictWarning").text, data.text)
        }
        // The helper lists a change of a whole series as the series itself, which is no date and has no `series`.
        function openWholeSeries(edit) {
            const series = Object.assign({}, fixtures.load_series.reply.series, {series: false})
            series.edit = Object.assign({}, find("Budget 2027").edit, {scope: "series"}, edit)
            app.openEvent(series)
            wait(20)
            return series
        }
        function test_whole_series_that_was_not_sent() {
            const series = openWholeSeries({})
            click("discard")
            compare(part("question").text, "Throw this change to the whole series away?")
            keyClick(Qt.Key_Escape)
            click("delete")
            compare(part("question").text, "Delete every date of this series? 6 guests will be notified.")
            click("answer-delete-whole")
            const request = asked("delete_event")[0]
            compare([request.scope, request.key, request.seen], ["series", series.key, series])
            answer("delete_event", {ok: false, code: "busy", message: "Busy."})
            click("edit-button")
            compare([app.page, part("editor").wholeSeries], ["editor", true])
            keyClick(Qt.Key_Escape)
        }
        // One date cannot be changed on its own then, and the open edit is known without a connection.
        function test_date_of_a_series_with_an_open_edit() {
            const edit = Object.assign({}, find("Budget 2027").edit, {scope: "series"})
            const series = Object.assign({}, fixtures.load_series.reply.series, {series: false, edit: edit})
            const accounts = JSON.parse(JSON.stringify(fixtures.accounts.reply.accounts))
            accounts[0].edits = [series]
            app.askAccounts()
            answer("accounts", {accounts: accounts})
            change("Team meeting", event => event.edit = edit)
            open("Team meeting")
            click("delete")
            compare(part("question").text, "Delete every date of this series? 6 guests will be notified.")
            click("answer-delete-series")
            const request = asked("delete_event")[0]
            compare([request.scope, request.key, request.seen], ["series", series.key, series])
            answer("delete_event", {ok: false, code: "busy", message: "Busy."})
            click("edit-button")
            compare([app.page, part("editor").wholeSeries, part("editor").seen], ["editor", true, series])
            compare(asked("load_series").length, 0)
            keyClick(Qt.Key_Escape)
            keyClick(Qt.Key_Delete)
            compare(part("event").asking, "delete-series")
        }
        // A date can have a title of its own, which the open edit of the series does not send.
        function test_conflict_opened_from_a_date_shows_the_series() {
            const conflict = find("Workshop with Bern").edit
            const edit = Object.assign({}, conflict, {scope: "series", changed: ["title"], theirs: Object.assign({}, conflict.theirs, {version: "8", title: "Weekly"})})
            const pending = Object.assign({}, fixtures.load_series.reply.series, {series: false, title: "My series title", edit: edit})
            const other = Object.assign({}, pending, {edit: Object.assign({}, edit, {theirs: Object.assign({}, edit.theirs, {version: "7", title: "Older"})})})
            const accounts = series => {
                const list = JSON.parse(JSON.stringify(fixtures.accounts.reply.accounts))
                list[0].edits = series
                app.askAccounts()
                answer("accounts", {accounts: list})
                wait(20)
            }
            accounts([])
            change("Team meeting", event => Object.assign(event, {title: "Exception title", edit: edit}))
            open("Exception title")
            // Without the series nothing true can be shown to choose from.
            verify(!part("mine-title") && !shown("choice-keep_mine"))
            // The version that is shown is the one that is confirmed, also when the accounts are read later.
            accounts([other])
            compare([part("mine-title").text, part("theirs-title").text], ["My series title", "Weekly"])
            click("choice-keep_mine")
            compare(asked("resolve_conflict").pop().shown_version, "8")
        }
        function test_conflict_of_a_whole_series_names_it() {
            const theirs = Object.assign({}, find("Workshop with Bern").edit.theirs)
            for (const [choices, texts] of [[["keep_mine", "keep_theirs"], ["Keep my series", "Keep their series"]],
                                            [["delete_anyway", "keep_theirs"], ["Delete series anyway", "Keep their series"]]]) {
                openWholeSeries({state: "conflict", choices: choices, theirs: theirs})
                compare(choices.map(each => part("choice-" + each).text), texts)
            }
        }
        function test_question_ends_when_the_event_changes_data() {
            return [
                {tag: "guests", values: {guests: 6}},
                {tag: "version", values: {version: "2"}},
                {tag: "key", values: {key: "other"}}
            ]
        }
        function test_question_ends_when_the_event_changes(data) {
            open("Pick up parcel")
            click("delete")
            wait(20)
            const button = part("answer-delete-date")
            mousePress(button)
            const place = button.mapToItem(app, button.width / 2, button.height / 2)
            app.openEvent(Object.assign({}, app.opened, data.values))
            compare(part("event").asking, "")
            mouseRelease(app, place.x, place.y)
            compare([app.page, asked("delete_event").length, part("event").asking], ["event", 0, ""])
        }
        function test_question_stays_for_the_same_event() {
            open("Pick up parcel")
            click("delete")
            app.openEvent(Object.assign({}, app.opened))
            compare(part("event").asking, "delete")
        }
        function test_refused_choice_says_why() {
            open("Workshop with Bern")
            click("choice-keep_mine")
            answer("resolve_conflict", {ok: false, code: "view_only", message: "Only the organizer can change this event."})
            compare([app.page, app.notices[0].text], ["event", "Only the organizer can change this event."])
            verify(shown("choice-keep_mine"))
        }
        function test_deleted_elsewhere() {
            open("Safety training, part 1")
            verify(shown("discard") && !shown("choice-keep_mine") && !part("version-title"))
            click("choice-create_again")
            const request = asked("resolve_conflict")[0]
            same(request, "resolve_conflict_create_again")
            verify(/^[0-9a-f]{32}$/.test(request.new_operation_id) && request.new_operation_id !== request.operation_id)
        }
        function test_series_deleted_elsewhere_can_only_be_discarded() {
            change("Safety training, part 1", event => event.edit.choices = [])
            open("Safety training, part 1")
            verify(shown("discard") && !shown("choice-create_again"))
        }
        function test_delete_against_a_change() {
            change("Workshop with Bern", event => Object.assign(event.edit, {operation: "delete", changed: [], choices: ["delete_anyway", "keep_theirs"]}))
            open("Workshop with Bern")
            compare(part("mine-where").text, "Room 7")
            verify(part("version-where").marked)
            click("choice-delete_anyway")
            compare(asked("resolve_conflict")[0].choice, "delete_anyway")
        }
        function test_discard_asks_first() {
            open("Budget 2027")
            click("discard")
            compare(asked("discard_edit").length, 0)
            keyClick(Qt.Key_Escape)
            compare([app.page, part("event").asking], ["event", ""])
            click("discard")
            click("answer-discard")
            same(asked("discard_edit")[0], "discard_edit")
        }
        function test_send_data() {
            return [
                {tag: "held", edit: {state: "held"}, send: true, discard: true},
                {tag: "failed", edit: {state: "failed", code: "unclear", message: "Unclear."}, send: true, discard: true},
                {tag: "series busy", edit: {state: "failed", code: "series_busy", message: "Busy."}, send: false, discard: true},
                {tag: "waiting", edit: {state: "waiting"}, send: false, discard: true},
                {tag: "sending", edit: {state: "sending"}, send: false, discard: false}
            ]
        }
        function test_send(data) {
            change("Handover", event => Object.assign(event.edit, data.edit))
            open("Handover")
            compare([shown("send"), shown("discard")], [data.send, data.discard])
            if (!data.send) return
            click("send")
            same(asked("send_edits")[0], "send_edits")
        }
        function test_page_follows_a_new_event_after_sending() {
            open("Handover")
            const key = app.opened.key
            change("Handover", event => Object.assign(event, {key: "sent", version: "1", edit: null}))
            compare(asked("event").map(each => each.key), [key])
            answer("event", {event: find("Handover")})
            compare([app.page, app.opened.key], ["event", "sent"])
            // From now on the days have it under this key.
            change("Handover", event => event.title = "Transfer")
            compare([asked("event").length, app.opened.title], [1, "Transfer"])
        }
        function test_page_waits_for_the_dates_of_a_sent_series() {
            const without = title => app.events.filter(event => event.title !== title)
            open("Pottery course")
            const read = coverage => {
                app.receive({event: "changed", what: ["events"]})
                answer("range", {events: without("Pottery course"), coverage: coverage})
                answer("event", {ok: false, code: "not_found", message: "This event no longer exists."})
            }
            read({complete: false, loading: true, read_at: null})
            compare([app.page, app.opened.title], ["event", "Pottery course"])
            read({complete: true, loading: false, read_at: null})
            compare([app.page, app.notices.length], ["calendar", 0])
        }
        function test_delete_of_an_event_that_is_not_found() {
            open("Pick up parcel")
            click("delete")
            click("answer-delete-date")
            answer("delete_event", {ok: false, code: "not_found", message: "This event no longer exists."})
            compare(app.notices[0].text, "This event was deleted or moved to a date far away.")
        }
        function test_delete_is_confirmed() {
            open("Pick up parcel")
            click("delete")
            compare(asked("delete_event").length, 0)
            click("answer-delete-date")
            const request = asked("delete_event")[0]
            for (const name of ["key", "scope"]) compare(request[name], fixtures.delete_event.request[name])
            compare(request.seen, find("Pick up parcel"))
            answer("delete_event")
            compare(app.page, "calendar")
        }
        function test_delete_of_a_whole_series_is_loaded_and_confirmed() {
            open("Team meeting")
            click("delete")
            click("answer-load-delete")
            compare(asked("delete_event").length, 0)
            answer("load_series")
            compare(part("question").text, "Delete every date of this series? 6 guests will be notified.")
            click("answer-delete-series")
            const request = asked("delete_event")[0]
            compare([request.scope, request.key], ["series", fixtures.load_series.reply.series.key])
            compare(request.seen, fixtures.load_series.reply.series)
        }
        function test_loading_ends_with_the_helper() {
            open("Team meeting")
            click("delete")
            click("answer-load-delete")
            app.disconnected()
            compare(part("event").asking, "")
        }
    }
}
