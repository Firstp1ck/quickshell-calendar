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

    property string page: "calendar" // or "event"
    property string view: "month" // or "week", "day"
    property string today
    property int minute: 0
    property string cursor
    property bool fromMonth: false // the day was opened from the month, and Escape returns there
    property var opened: null // the event on the event page

    property bool helperRunning: false
    property bool ready: false // the settings are known, so ranges can be asked for
    property bool helperStopped: false
    property int lastId: 0
    property var pending: ({}) // request id: function that gets the reply and returns true when it handled an error
    property int generation: 0
    property bool waitingForRange: false
    property bool accountsAgain: false
    property bool accountsAsked: false
    property string message: ""

    property var settings: ({default_calendar: null, first_weekday: "monday", background_sync: true})
    property var events: []
    property string eventsText: "[]"
    property var loaded: ({start: "", end: ""})
    property var coverage: ({complete: true, loading: false, read_at: null})
    property var accounts: null // null until the first answer
    property var goaProblem: null
    property var calendars: []
    property var status: null
    property double syncAsked: 0

    readonly property string firstDay: !cursor ? "" : view === "month" ? Days.monthGrid(cursor, settings.first_weekday)[0].date
        : view === "week" ? Days.weekStart(cursor, settings.first_weekday) : cursor
    readonly property int dayCount: view === "month" ? 42 : view === "week" ? 7 : 1
    readonly property string endDay: firstDay ? Days.addDays(firstDay, dayCount) : ""
    readonly property bool rangeLoaded: loaded.start <= firstDay && endDay <= loaded.end
    readonly property bool loading: helperRunning && (!ready || waitingForRange && !rangeLoaded || coverage.loading)
    readonly property var currentView: page === "event" ? eventView : view === "month" ? monthView : timeGrid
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
        add(ready && rangeLoaded && !coverage.complete && !coverage.loading, "May be out of date", theme.warning)
        add(status?.waiting, status?.waiting + " waiting", theme.ink)
        add(status?.held, status?.held + " on hold", theme.ink)
        add(status?.failed, status?.failed + " not sent", theme.error)
        add(status?.conflicts, Words.count(status?.conflicts, "conflict", "conflicts"), theme.warning)
        return list
    }

    signal request(var message)
    signal dismiss()
    signal addRequested(string day)
    signal editRequested(var event)
    signal deleteRequested(var event)
    signal accountsRequested()

    color: theme.surface
    radius: theme.radius
    border.color: theme.primary

    Component.onCompleted: tick()
    onActiveChanged: if (active) {
        tick()
        syncIfOld()
    }
    onFirstDayChanged: Qt.callLater(app.askRange)
    onDayCountChanged: Qt.callLater(app.askRange)
    onLoadingChanged: slow.passed = false
    onPageChanged: Qt.callLater(app.focusPage)
    onViewChanged: {
        if (!header.activeFocus) Qt.callLater(app.focusDay)
    }

    function tick() {
        const now = clock()
        const two = number => String(number).padStart(2, "0")
        const day = now.getFullYear() + "-" + two(now.getMonth() + 1) + "-" + two(now.getDate())
        // A window that stays open over midnight moves on with the day it showed.
        if (!cursor || cursor === today) cursor = day
        today = day
        minute = now.getHours() * 60 + now.getMinutes()
        minuteTimer.interval = 60050 - now.getSeconds() * 1000 - now.getMilliseconds()
        minuteTimer.restart()
    }

    // Helper

    function connected() {
        helperRunning = true
        send("hello", {}, reply => {
            if (reply.ok) takeSettings(reply)
            ready = true
            askRange()
            askCalendars()
            askAccounts()
        })
    }
    function disconnected() {
        helperRunning = false
        helperStopped = true
        ready = false
        waitingForRange = false
        accountsAsked = false
        pending = {}
        status = null
    }
    function send(name, fields, done) {
        if (!helperRunning) return
        lastId += 1
        pending[lastId] = done
        request(Object.assign({id: lastId, request: name}, fields))
    }
    function receive(data) {
        helperStopped = false
        if (data.event === "changed") {
            if (data.what.includes("settings")) send("settings", {}, reply => { if (reply.ok) takeSettings(reply) })
            if (data.what.includes("events")) askRange()
            if (data.what.includes("calendars")) askCalendars()
            if (data.what.includes("accounts")) askAccounts()
        } else if (data.event === "status") {
            const first = !status
            status = data
            if (first) syncIfOld()
        } else if (pending[data.reply]) {
            const done = pending[data.reply]
            delete pending[data.reply]
            if (!done(data) && !data.ok) message = data.message
        }
    }
    function takeSettings(reply) {
        settings = reply.settings
        if (reply.problem) message = reply.problem.message
    }
    function askRange() {
        if (!ready || !firstDay) return
        generation += 1
        const asked = generation
        waitingForRange = true
        send("range", {start: firstDay, end: endDay, generation: asked}, reply => {
            if (asked !== generation) return
            waitingForRange = false
            if (reply.ok) takeRange(reply)
        })
    }
    function takeRange(reply) {
        const text = JSON.stringify(reply.events)
        loaded = {start: reply.start, end: reply.end}
        coverage = reply.coverage
        // The same events must not rebuild the view.
        if (text === eventsText) return
        eventsText = text
        events = reply.events
        if (!opened) return
        opened = events.find(event => event.key === opened.key) ?? null
        if (opened) return
        page = "calendar"
        message = "The event was moved or removed."
    }
    function askCalendars() {
        send("calendars", {}, reply => { if (reply.ok) calendars = reply.calendars })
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
            if (accountsAgain) askAccounts()
            // Another process, such as the background sync, is reading the accounts.
            else if (reply.code === "busy") accountsRetry.restart()
            return reply.code === "busy"
        })
    }
    function sync() {
        message = ""
        syncAsked = clock().getTime()
        send("sync", {}, () => {})
    }
    function syncIfOld() {
        if (!active || !status || status.syncing) return
        const old = clock().getTime() - 120000
        const last = status.synced_at ? new Date(status.synced_at).getTime() : 0
        if (last < old && syncAsked < old) sync()
    }

    // Moving around

    function pick(day) {
        message = ""
        // The focused event may not be on the new day.
        if (page === "calendar" && currentView.activeFocus) currentView.focusDay()
        cursor = day
    }
    function show(name) {
        message = ""
        fromMonth = false
        page = "calendar"
        if (view === "month" && name !== "month") Qt.callLater(timeGrid.showWorkday)
        view = name
    }
    function openDay(day) {
        const origin = view === "month"
        pick(day)
        show("day")
        fromMonth = origin
    }
    function openEvent(event) {
        message = ""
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
    function back() {
        if (page !== "calendar") page = "calendar"
        else if (fromMonth) show("month")
        else dismiss()
    }
    function focusPage() {
        if (page === "calendar") opened = null
        currentView.forceActiveFocus()
    }
    // A view that opens starts at the day, not at the event that had the focus there before.
    function focusDay() {
        if (page === "calendar") currentView.focusDay()
    }
    function arrow(right, down) {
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
        if (event && Words.canChange(event)) deleteRequested(event)
    }

    Keys.onLeftPressed: arrow(-1, 0)
    Keys.onRightPressed: arrow(1, 0)
    Keys.onUpPressed: arrow(0, -1)
    Keys.onDownPressed: arrow(0, 1)
    Shortcut { sequence: "D"; onActivated: app.show("day") }
    Shortcut { sequence: "W"; onActivated: app.show("week") }
    Shortcut { sequence: "M"; onActivated: app.show("month") }
    Shortcut { sequence: "T"; onActivated: app.showToday() }
    Shortcut { sequence: "N"; onActivated: app.addRequested(app.cursor) }
    Shortcut { sequence: "Delete"; onActivated: app.deleteFocused() }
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
                    visible: app.page === "event"
                    text: "\uf053"
                    hint: "Back (Esc)"
                    onClicked: app.back()
                }
                LabelText {
                    objectName: "title"
                    Layout.fillWidth: true
                    text: app.page === "event" ? "Event" : app.view === "week"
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
                        onClicked: app.addRequested(app.cursor)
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
                        onClicked: app.dismiss()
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
                onEditRequested: event => app.editRequested(event)
                onDeleteRequested: event => app.deleteRequested(event)
                onLinkRequested: event => app.send("open_link", {key: event.key}, () => {})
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

        RowLayout {
            objectName: "status"
            Layout.fillWidth: true
            Layout.maximumHeight: 24
            visible: app.notices.length > 0 || app.signIn.length > 0
            spacing: app.theme.unit * 2
            Repeater {
                model: app.notices
                LabelText {
                    required property var modelData
                    required property int index
                    // Only the first one, which can be a long message, is shortened.
                    Layout.fillWidth: index === 0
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
                objectName: "signIn"
                visible: app.signIn.length > 0 && !app.message && !app.helperStopped
                implicitHeight: 24
                outlined: true
                readonly property string who: app.signIn.length === 1 ? app.signIn[0].label : app.signIn.length + " accounts"
                text: app.width < 800 ? "Sign in" : "Sign in to " + who
                Accessible.name: "Sign in to " + who
                onClicked: app.accountsRequested()
            }
        }
    }
}
