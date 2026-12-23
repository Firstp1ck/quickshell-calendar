pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import "layout.js" as Days
import "words.js" as Words

// The whole window without its helper process. The owner sends what `request` holds, passes every line of
// the helper to receive(), and calls connected() and disconnected() when the helper starts and ends.
Rectangle {
    id: app
    readonly property Theme theme: Theme {}
    property bool active: Window.active
    property string dismissHint: "Hide calendar (Esc)"
    property var clock: () => new Date()

    property bool quits: false // dismissing ends the program, and an open draft with it
    property string page: "calendar" // or "event", "editor"
    property string view: "month" // or "week", "day"
    property string today
    property int minute: 0
    property string cursor
    property string cameFrom: "" // the view the day was opened from, where Escape returns to
    property var opened: null // the event on the event page

    property bool helperRunning: false
    property bool ready: false // the settings are known, so ranges can be asked for
    property bool helperStopped: false
    property int lastId: 0
    property var pending: ({}) // request id: {name, done}; done gets the reply and returns true when it handled an error
    property var newest: ({}) // request name: id of its newest request, for the requests in snapshots
    readonly property var snapshots: ["settings", "calendars", "accounts", "range"]
    property int generation: 0
    property bool waitingForRange: false
    property bool accountsAgain: false
    property bool accountsAsked: false
    property string message: ""
    property string messageFrom: "" // the request that failed

    property var settings: ({default_calendar: null, first_weekday: "monday", background_sync: true})
    property var events: []
    property string eventsText: "[]"
    property var loaded: ({start: "", end: ""})
    property var coverage: ({complete: true, loading: false, read_at: null})
    property var accounts: null // null until the first answer
    property var goaProblem: null
    property var calendars: []
    property string defaultCalendar
    property int seriesAsked: 0 // counts the loaded series, so a cancelled one is ignored
    property var saving: null // the message of the save without a reply yet
    property bool outdated: false // the draft waits for the current version of its event
    property var status: null
    property double syncAsked: 0
    property var syncedAccounts: [] // the accounts known at the last sync, whether it worked or not

    readonly property string firstDay: !cursor ? "" : view === "month" ? Days.monthGrid(cursor, settings.first_weekday)[0].date
        : view === "week" ? Days.weekStart(cursor, settings.first_weekday) : cursor
    readonly property int dayCount: view === "month" ? 42 : view === "week" ? 7 : 1
    readonly property string endDay: firstDay ? Days.addDays(firstDay, dayCount) : ""
    readonly property bool rangeLoaded: loaded.start <= firstDay && endDay <= loaded.end
    readonly property bool loading: helperRunning && (!ready || waitingForRange && !rangeLoaded || coverage.loading)
    readonly property var currentView: page === "event" ? eventView : page === "editor" ? editor : view === "month" ? monthView : timeGrid
    readonly property var signIn: (accounts ?? []).filter(each =>
        each.state === "active" && (status ? status.sign_in.includes(each.account) : each.attention))
    // Why there is nothing to show, or null.
    readonly property var welcome: {
        if (!accounts || events.length || accounts.some(each => each.state === "active")) return null
        if (goaProblem) return {title: "Accounts are not available", text: goaProblem.message}
        if (accounts.length) return {title: "No account is switched on", text: "Switch on an account to see its events here."}
        return {title: "Welcome", text: "Add a Google or Microsoft account to see your events here."}
    }
    readonly property var notices: {
        if (helperStopped) return [{text: "The calendar helper stopped and starts again in a moment", tone: theme.error}]
        if (message) return [{text: message, tone: theme.error}]
        const list = []
        const add = (number, text, tone) => { if (number) list.push({text: text, tone: tone}) }
        add(slow.passed, "Loading…", theme.primary)
        add(status?.offline, "Offline" + (status?.synced_at ? ", as of " + Words.momentText(status.synced_at, today) : ""), theme.warning)
        add(status?.conflicts, Words.count(status?.conflicts, "conflict", "conflicts"), theme.warning)
        add(status?.failed, status?.failed + " not sent", theme.error)
        add(status?.held, status?.held + " on hold", theme.ink)
        add(status?.waiting, status?.waiting + " waiting", theme.ink)
        add(ready && rangeLoaded && !coverage.complete && !coverage.loading, "May be out of date", theme.warning)
        return list
    }
    // The most important notices come first, and the last ones give way in a small window.
    readonly property var shownNotices: {
        const list = notices.slice()
        // Not the width of the line, which grows with its notices.
        const room = width - 2 * theme.inset - (signInButton.visible ? signInButton.implicitWidth + theme.gap : 0)
        const needed = () => list.reduce((sum, each) => sum + Math.ceil(statusFont.advanceWidth(each.text)) + theme.gap, 0)
        while (list.length > 1 && needed() > room) list.pop()
        return list
    }

    signal request(var message)
    signal dismiss()
    signal accountsRequested()

    color: theme.surface
    radius: theme.radius
    border.color: theme.primary

    Component.onCompleted: tick()
    onActiveChanged: if (active) {
        tick()
        syncIfNeeded(true)
    }
    onFirstDayChanged: askRange()
    onDayCountChanged: askRange()
    onLoadingChanged: slow.passed = false
    onPageChanged: Qt.callLater(app.focusPage)
    onViewChanged: {
        if (!header.activeFocus) Qt.callLater(app.focusDay)
    }

    function tick() {
        const now = clock()
        const nowShown = view !== "month" && timeGrid.nowShown()
        const two = number => String(number).padStart(2, "0")
        const day = now.getFullYear() + "-" + two(now.getMonth() + 1) + "-" + two(now.getDate())
        // A window that stays open over midnight moves on with the day it showed.
        const midnight = day !== today
        if (!cursor || cursor === today) cursor = day
        today = day
        minute = now.getHours() * 60 + now.getMinutes()
        if (midnight && nowShown && timeGrid.days.includes(today)) timeGrid.showWorkday()
        minuteTimer.interval = 60050 - now.getSeconds() * 1000 - now.getMilliseconds()
        minuteTimer.restart()
    }

    // Helper

    function connected() {
        helperRunning = true
        askSettings()
    }
    function disconnected() {
        helperRunning = false
        helperStopped = true
        ready = false
        waitingForRange = false
        accountsAsked = false
        cancelSeries()
        pending = {}
        newest = {}
        status = null
        if (messageFrom) report("")
    }
    function send(name, fields, done) {
        if (!helperRunning) return
        lastId += 1
        // hello holds the settings too and is only sent until its reply, so both count as one.
        const topic = name === "hello" ? "settings" : name
        pending[lastId] = {name: topic, done: done}
        newest[topic] = lastId
        request(Object.assign({id: lastId, request: name}, fields))
    }
    function receive(data) {
        helperStopped = false
        if (data.event === "changed") {
            if (data.what.includes("settings")) askSettings()
            if (data.what.includes("events")) askRange()
            if (data.what.includes("calendars")) askCalendars()
            if (data.what.includes("accounts")) askAccounts()
        } else if (data.event === "status") {
            const first = !status
            status = data
            syncIfNeeded(first)
        } else if (pending[data.reply]) {
            const request = pending[data.reply]
            delete pending[data.reply]
            // Replies can overtake each other, so only the newest request for a snapshot counts.
            if (snapshots.includes(request.name) && newest[request.name] !== data.reply) return
            if (data.ok && messageFrom === request.name) report("")
            if (!request.done(data) && !data.ok) report(data.message, request.name)
        }
    }
    function report(text, from) {
        message = text
        messageFrom = from ?? ""
    }
    function askSettings() {
        send(ready ? "settings" : "hello", {}, reply => {
            if (reply.ok) {
                settings = reply.settings
                if (reply.problem) report(reply.problem.message, "settings")
            }
            if (ready) return
            ready = true
            // The reply may have been lost after the edit was stored. The same request is stored only once.
            if (saving) sendSave()
            askRange()
            askCalendars()
            askAccounts()
        })
    }
    // Several reasons to read the days at once make one request.
    function askRange() {
        Qt.callLater(app.sendRange)
    }
    function sendRange() {
        if (!ready || !firstDay) return
        generation += 1
        waitingForRange = true
        send("range", {start: firstDay, end: endDay, generation: generation}, reply => {
            if (reply.ok && reply.generation !== generation) return
            waitingForRange = false
            if (reply.ok) takeRange(reply)
        })
    }
    function takeRange(reply) {
        const text = JSON.stringify(reply.events)
        const before = events
        loaded = {start: reply.start, end: reply.end}
        coverage = reply.coverage
        // The same events must not rebuild the view.
        if (text !== eventsText) {
            eventsText = text
            events = reply.events
            if (opened) follow(opened, before)
        }
        if (outdated && opened && opened.version !== editor.seen?.version) {
            outdated = false
            editor.rebase(opened)
        }
    }
    // Show the current state of the open event.
    function follow(event, before) {
        const wasNew = event.edit?.operation === "create"
        opened = events.find(each => each.key === event.key) ?? null
        // After a new event was sent it has another key.
        if (!opened && wasNew) opened = events.find(each => !before.some(old => old.key === each.key)
            && ["calendar", "title", "all_day", "start_date", "start_time"].every(name => each[name] === event[name])) ?? null
        if (opened || page !== "event") return
        page = "calendar"
        if (!wasNew) report("The event was moved or removed.")
    }
    function askCalendars() {
        send("calendars", {}, reply => {
            if (!reply.ok) return
            calendars = reply.calendars
            defaultCalendar = reply.default_calendar ?? ""
        })
    }
    // The helper wants the next accounts request only after the reply to the last one.
    function askAccounts() {
        accountsAgain = accountsAsked
        if (accountsAsked) return
        accountsAsked = true
        send("accounts", {}, reply => {
            accountsAsked = false
            if (reply.ok) {
                accounts = reply.accounts
                goaProblem = reply.goa_problem
            }
            syncIfNeeded(false)
            if (accountsAgain) askAccounts()
            // Another process, such as the background sync, is reading the accounts.
            else if (reply.code === "busy") accountsRetry.restart()
            return reply.code === "busy"
        })
    }
    function sync() {
        report("")
        syncAsked = clock().getTime()
        const before = syncedAccounts
        syncedAccounts = (accounts ?? []).map(each => each.account)
        syncRetry.stop()
        send("sync", {}, reply => {
            if (reply.started) return
            // Another process is reading and may have missed an added account.
            syncRetry.before = before
            syncRetry.restart()
        })
    }
    // Reads an account once that was just added, and with `aged` also when the last sync is some time ago.
    function syncIfNeeded(aged) {
        if (!active || !status || status.syncing) return
        const old = clock().getTime() - 120000
        const last = status.synced_at ? new Date(status.synced_at).getTime() : 0
        const added = !accountsAsked && (accounts ?? []).some(each =>
            each.state === "active" && !each.synced_at && !each.problem && !syncedAccounts.includes(each.account))
        if (aged && last < old && syncAsked < old || added) sync()
    }

    // Changing events

    function openEditor(values, event, whole) {
        report("")
        saving = null
        outdated = false
        editor.open(values, event, whole)
        page = "editor"
    }
    // A new event at `time`, for the whole day when `time` is empty, or at a sensible time without one.
    function addEvent(day, time) {
        if (!defaultCalendar) {
            report("There is no calendar for new events.")
            return
        }
        const start = time || (day === today ? String(Math.min(23, Math.floor(minute / 60) + 1)).padStart(2, "0") + ":00" : "09:00")
        const end = Days.addMinutes(day, start, 60)
        const allDay = time === ""
        openEditor({calendar: defaultCalendar, title: "", location: "", notes: "", all_day: allDay, start_date: day,
            start_time: allDay ? null : start, end_date: allDay ? day : end.day, end_time: allDay ? null : end.time,
            repeat: null, reminders: null}, null, false)
    }
    function save(message) {
        saving = message
        sendSave()
    }
    function sendSave() {
        const message = saving
        send("save_event", message, reply => {
            if (saving !== message) return true
            saving = null
            if (reply.ok) {
                opened = null
                page = "calendar"
                if (message.scope === "event") pick(message.fields.start_date)
                return true
            }
            editor.failed(reply)
            if (reply.code === "changed_again") updateDraft()
            return true
        })
    }
    function updateDraft() {
        if (editor.wholeSeries) loadSeries(editor.seen, series => editor.rebase(series))
        else {
            outdated = true
            askRange()
        }
    }
    function loadSeries(event, done) {
        seriesAsked += 1
        const asked = seriesAsked
        send("load_series", {key: event.key}, reply => {
            if (asked !== seriesAsked) return true
            eventView.asking = ""
            if (reply.ok) done(reply.series)
        })
    }
    function cancelSeries() {
        seriesAsked += 1
        if (eventView.asking === "loading") eventView.asking = ""
    }
    function askSeries(event, purpose) {
        report("")
        eventView.asking = "loading"
        loadSeries(event, series => {
            if (purpose === "edit") {
                openEditor(series, series, true)
                return
            }
            eventView.series = series
            eventView.asking = "delete-series"
        })
    }
    function deleteEvent(event, whole) {
        send("delete_event", {operation_id: editor.newId(), key: event.key, scope: whole ? "series" : "event", seen: event}, reply => {
            if (reply.ok && page === "event") page = "calendar"
        })
    }
    function resolve(event, choice) {
        send("resolve_conflict", {operation_id: event.edit.operation_id, choice: choice, shown_version: event.edit.theirs?.version ?? null,
            new_operation_id: choice === "create_again" ? editor.newId() : null}, () => {})
    }

    // Moving around

    function pick(day) {
        report("")
        // The focused event may not be on the new day.
        if (page === "calendar" && currentView.activeFocus) currentView.focusDay()
        cursor = day
    }
    function show(name) {
        report("")
        cameFrom = ""
        page = "calendar"
        if (view === "month" && name !== "month") Qt.callLater(timeGrid.showWorkday)
        view = name
    }
    function openDay(day) {
        const origin = view
        pick(day)
        show("day")
        cameFrom = origin
    }
    function openEvent(event) {
        report("")
        opened = event
        page = "event"
    }
    function step(by) {
        pick(view === "month" ? Days.addMonths(cursor, by) : Days.addDays(cursor, by * dayCount))
    }
    function showToday() {
        page = "calendar"
        pick(today)
        timeGrid.showWorkday()
    }
    function close() {
        if (quits && page === "editor" && editor.dirty) editor.back()
        else dismiss()
    }
    function back() {
        if (page === "editor") editor.back()
        else if (page === "event" && eventView.asking) eventView.answer("")
        else if (page === "event") page = "calendar"
        else if (cameFrom) show(cameFrom)
        else dismiss()
    }
    function focusPage() {
        if (page === "calendar") opened = null
        if (page !== "event") cancelSeries()
        if (page === "editor") editor.focusTitle()
        else currentView.forceActiveFocus()
    }
    // A view that opens starts at the day, not at the event that had the focus there before.
    function focusDay() {
        if (page === "calendar") currentView.focusDay()
    }
    function arrow(right, down) {
        if (page === "editor") return
        if (page === "event") {
            eventView.scroll(down)
            return
        }
        if (view === "month") pick(Days.addDays(cursor, right + 7 * down))
        else if (right) pick(Days.addDays(cursor, right))
        else timeGrid.stepEvent(down)
        if (right || view === "month") currentView.forceActiveFocus()
    }
    function deleteFocused() {
        const event = page === "event" ? opened : currentView.focusedEvent
        if (!event || !Words.canChange(event)) return
        openEvent(event)
        eventView.asking = "delete"
    }

    Keys.onLeftPressed: arrow(-1, 0)
    Keys.onRightPressed: arrow(1, 0)
    Keys.onUpPressed: arrow(0, -1)
    Keys.onDownPressed: arrow(0, 1)
    Shortcut { sequence: "D"; enabled: app.page !== "editor"; onActivated: app.show("day") }
    Shortcut { sequence: "W"; enabled: app.page !== "editor"; onActivated: app.show("week") }
    Shortcut { sequence: "M"; enabled: app.page !== "editor"; onActivated: app.show("month") }
    Shortcut { sequence: "T"; enabled: app.page !== "editor"; onActivated: app.showToday() }
    Shortcut { sequence: "N"; enabled: app.page !== "editor"; onActivated: app.addEvent(app.cursor) }
    Shortcut { sequence: "Delete"; enabled: app.page !== "editor"; onActivated: app.deleteFocused() }
    Shortcut { sequence: "Ctrl+S"; enabled: app.page === "editor"; onActivated: editor.save() }
    Shortcut { sequence: "Escape"; onActivated: app.back() }

    Timer {
        id: minuteTimer
        onTriggered: app.tick()
    }
    Timer {
        interval: 300000
        repeat: true
        running: app.active
        onTriggered: app.sync()
    }
    Timer {
        id: accountsRetry
        interval: 3000
        onTriggered: if (app.ready) app.askAccounts()
    }
    Timer {
        id: syncRetry
        property var before: []
        interval: 3000
        onTriggered: {
            app.syncedAccounts = before
            app.syncIfNeeded(false)
        }
    }
    // Quick answers must not make the status line flash.
    Timer {
        id: slow
        property bool passed: false
        interval: 400
        running: app.loading && !passed
        onTriggered: passed = true
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: app.theme.inset
        spacing: app.theme.unit

        FocusScope {
            id: header
            Layout.fillWidth: true
            implicitHeight: app.theme.control

            component HeaderButton: ActionButton {
                symbol: true
                focusPolicy: Qt.TabFocus
            }

            RowLayout {
                anchors.fill: parent
                spacing: app.theme.unit
                HeaderButton {
                    objectName: "back"
                    visible: app.page !== "calendar"
                    text: "\uf053"
                    hint: "Back (Esc)"
                    onClicked: app.back()
                }
                LabelText {
                    objectName: "title"
                    Layout.fillWidth: true
                    text: app.page === "event" ? "Event" : app.page === "editor" ? editor.heading : app.view === "week"
                        ? Words.weekTitle(app.firstDay, Days.addDays(app.firstDay, 6))
                        : app.view === "day" ? Words.plainDate(app.cursor) : Words.monthTitle(app.cursor)
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: app.theme.button
                    font.pixelSize: app.theme.heading
                    font.bold: true
                    color: app.theme.primary
                    Accessible.role: Accessible.Heading
                    Accessible.name: text
                }
                Row {
                    visible: app.page === "calendar"
                    HeaderButton {
                        objectName: "previous"
                        text: "\uf053"
                        hint: "Previous " + app.view
                        onClicked: app.step(-1)
                    }
                    HeaderButton {
                        objectName: "today"
                        symbol: false
                        text: "Today"
                        hint: "Today (T)"
                        onClicked: app.showToday()
                    }
                    HeaderButton {
                        objectName: "next"
                        text: "\uf054"
                        hint: "Next " + app.view
                        onClicked: app.step(1)
                    }
                }
                Choice {
                    objectName: "views"
                    visible: app.page === "calendar"
                    spacing: 2
                    options: [{value: "day", text: "Day"}, {value: "week", text: "Week"}, {value: "month", text: "Month"}]
                    value: app.view
                    onChosen: value => app.show(value)
                }
                Row {
                    HeaderButton {
                        objectName: "add"
                        visible: app.page === "calendar"
                        text: "\uf067"
                        hint: "New event (N)"
                        onClicked: app.addEvent(app.cursor)
                    }
                    HeaderButton {
                        objectName: "refresh"
                        visible: app.page === "calendar"
                        enabled: app.ready && !app.status?.syncing
                        text: "\uf021"
                        hint: app.status?.syncing ? "Refreshing" : "Refresh"
                        onClicked: app.sync()
                    }
                    HeaderButton {
                        objectName: "settings"
                        visible: app.page === "calendar"
                        text: "\uf013"
                        hint: "Accounts and settings"
                        onClicked: app.accountsRequested()
                    }
                    HeaderButton {
                        objectName: "close"
                        text: "\uf00d"
                        hint: app.dismissHint
                        onClicked: app.close()
                    }
                }
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: app.theme.line }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            MonthView {
                id: monthView
                objectName: "month"
                anchors.fill: parent
                visible: app.page === "calendar" && app.view === "month" && !app.welcome
                events: app.view === "month" ? app.events : []
                firstDay: Days.monthGrid(app.cursor || "2000-01-01", app.settings.first_weekday)[0].date
                cursor: app.cursor
                today: app.today
                onDayPicked: day => app.pick(day)
                onDayOpened: day => app.openDay(day)
                onEventOpened: event => app.openEvent(event)
            }
            TimeGrid {
                id: timeGrid
                objectName: "time"
                anchors.fill: parent
                visible: app.page === "calendar" && app.view !== "month" && !app.welcome
                events: app.view === "month" ? [] : app.events
                firstDay: app.view === "day" ? app.cursor : Days.weekStart(app.cursor || "2000-01-01", app.settings.first_weekday)
                dayCount: app.view === "day" ? 1 : 7
                cursor: app.cursor
                today: app.today
                minute: app.minute
                complete: app.rangeLoaded && app.coverage.complete
                onSlotPicked: (day, time) => app.addEvent(day, time)
                onDayPicked: day => app.pick(day)
                onDayOpened: day => app.openDay(day)
                onEventOpened: event => app.openEvent(event)
            }
            EventView {
                id: eventView
                objectName: "event"
                readonly property var calendar: app.calendars.find(each => each.calendar === app.opened?.calendar)
                anchors.fill: parent
                visible: app.page === "event"
                event: app.opened
                calendarName: calendar?.name ?? app.opened?.edit?.calendar_name ?? ""
                accountLabel: (app.accounts ?? []).find(each => each.account === app.opened?.account)?.label
                    ?? app.opened?.edit?.account_label ?? ""
                onEditRequested: event => app.openEditor(event, event, false)
                onDeleteRequested: (event, whole) => app.deleteEvent(event, whole)
                onSeriesRequested: (event, purpose) => app.askSeries(event, purpose)
                onLoadingCancelled: app.cancelSeries()
                onSendRequested: event => app.send("send_edits", {operation_ids: [event.edit.operation_id]}, () => {})
                onDiscardRequested: event => app.send("discard_edit", {operation_id: event.edit.operation_id}, () => {})
                onChoiceMade: (event, choice) => app.resolve(event, choice)
                onLinkRequested: event => app.send("open_link", {key: event.key}, () => {})
            }
            EventEditor {
                id: editor
                objectName: "editor"
                anchors.fill: parent
                visible: app.page === "editor"
                calendars: app.calendars.filter(each => each.writable
                    && app.accounts?.some(account => account.account === each.account && account.state === "active"))
                accounts: app.accounts ?? []
                ready: app.ready
                today: app.today
                onSaveRequested: message => app.save(message)
                onClosed: {
                    app.saving = null
                    app.outdated = false
                    app.page = app.opened ? "event" : "calendar"
                }
            }
            ColumnLayout {
                objectName: "welcome"
                visible: !!app.welcome && app.page === "calendar"
                anchors.centerIn: parent
                width: Math.min(parent.width, 420)
                spacing: 12
                LabelText {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: app.welcome?.title ?? ""
                    font.pixelSize: app.theme.heading
                    font.bold: true
                    color: app.theme.primary
                }
                LabelText {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: app.welcome?.text ?? ""
                    wrapMode: Text.Wrap
                }
                ActionButton {
                    objectName: "accounts"
                    Layout.alignment: Qt.AlignHCenter
                    outlined: true
                    selected: true
                    text: "Accounts"
                    onClicked: app.accountsRequested()
                }
            }
        }

        FontMetrics {
            id: statusFont
            font.family: app.theme.face
            font.pixelSize: app.theme.small
        }
        RowLayout {
            objectName: "status"
            Layout.fillWidth: true
            Layout.maximumHeight: app.theme.strip
            visible: app.notices.length > 0 || app.signIn.length > 0
            spacing: app.theme.gap
            Repeater {
                model: app.shownNotices
                LabelText {
                    required property var modelData
                    // A long message stands alone and is shortened.
                    Layout.fillWidth: app.shownNotices.length === 1
                    Layout.maximumWidth: Math.ceil(implicitWidth)
                    text: modelData.text
                    font.pixelSize: app.theme.small
                    color: modelData.tone
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
            }
            Item { Layout.fillWidth: true; Layout.preferredWidth: 0 }
            ActionButton {
                id: signInButton
                objectName: "signIn"
                visible: app.signIn.length > 0 && !app.message && !app.helperStopped
                implicitHeight: app.theme.strip
                outlined: true
                readonly property string who: app.signIn.length === 1 ? app.signIn[0].label : app.signIn.length + " accounts"
                text: app.width < 800 ? "Sign in" : "Sign in to " + who
                Accessible.name: "Sign in to " + who
                onClicked: app.accountsRequested()
            }
        }
    }
}
