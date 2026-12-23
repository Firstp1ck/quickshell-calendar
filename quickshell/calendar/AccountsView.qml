pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "words.js" as Words

// The accounts with their calendars, edits that need the user, and the settings. On the first run it is the welcome page.
FocusScope {
    id: view
    readonly property Theme theme: Theme {}
    property bool firstRun: false
    property bool ready: true // the settings are known and can be saved
    property var accounts: []
    property var calendars: []
    property var wishes: ({}) // account or calendar: how the user just switched it
    property var settings: ({})
    property string defaultCalendar
    property var settingProblems: ({})
    property bool installed: true
    property bool installing: false
    property bool justInstalled: false
    property string installProblem
    property string goaProblem
    property string addProblem
    property bool syncing: false
    property string today
    property string asking: "" // the operation ID of the edit that may be discarded
    signal accountsRequested()
    signal installRequested()
    signal accountSwitched(string account, bool on)
    signal calendarSwitched(string calendar, bool on)
    signal settingChanged(string name, var value)
    signal sendRequested(var event)
    signal discardRequested(var event)
    signal eventOpened(var event)
    signal finished()

    readonly property var edits: [].concat(...accounts.map(account =>
        account.edits.filter(event => Words.stays(event.edit, account)).map(event => ({event: event, account: account}))))
    readonly property var writable: calendars.filter(each => each.writable
        && accounts.some(account => account.account === each.account && account.state === "active"))
    onVisibleChanged: asking = ""
    // Not where the focus was when the page was last open.
    function focusTop() {
        body.forceActiveFocus()
        body.contentY = 0
    }

    function scrollTo(y) {
        body.contentY = Math.max(0, Math.min(body.contentHeight - body.height, y))
    }
    function scroll(by) {
        scrollTo(body.contentY + by * theme.hour)
    }
    readonly property Item focused: Window.activeFocusItem
    onFocusedChanged: {
        if (!activeFocus || !focused || focused === body) return
        for (let each = focused; each !== page; each = each.parent) if (!each) return
        reveal(focused)
    }
    // A new problem appears below the button that was pressed, which can be the last line in sight.
    property Item fresh: null
    function showFresh() {
        if (fresh?.visible) reveal(fresh)
        fresh = null
    }
    function reveal(item) {
        const top = item.mapToItem(page, 0, 0).y
        scrollTo(Math.max(top + item.height + theme.unit - body.height, Math.min(body.contentY, top - theme.unit)))
    }

    component Heading: LabelText {
        Layout.topMargin: view.theme.unit
        font.pixelSize: view.theme.small
        color: view.theme.muted
        Accessible.role: Accessible.Heading
        Accessible.name: text
    }
    component Problem: LabelText {
        id: problem
        visible: !!text
        onVisibleChanged: if (visible) view.fresh = problem
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        font.pixelSize: view.theme.small
        color: view.theme.error
        Accessible.role: Accessible.AlertMessage
        Accessible.name: text
    }
    component Installation: ColumnLayout {
        id: installation
        property string name
        Layout.fillWidth: true
        spacing: 2
        RowLayout {
            Layout.fillWidth: true
            spacing: view.theme.gap
            LabelText {
                objectName: installation.name + "-text"
                Layout.fillWidth: true
                text: view.installed ? "Installed. From now on, open Quickshell Calendar from the application menu."
                    : "Install the calendar to get a menu entry, sync in the background and see reminders while the window is closed."
                wrapMode: Text.Wrap
                font.pixelSize: view.theme.small
                color: view.installed ? view.theme.primary : view.theme.muted
            }
            ActionButton {
                objectName: installation.name + "-button"
                visible: !view.installed
                enabled: view.ready && !view.installing
                outlined: true
                text: view.installing ? "Installing…" : "Install"
                onClicked: view.installRequested()
            }
        }
        Problem {
            objectName: installation.name + "-problem"
            text: view.installProblem
        }
    }
    component Setting: ColumnLayout {
        id: setting
        property string name
        property string text
        default property alias content: control.data
        Layout.fillWidth: true
        spacing: 2
        RowLayout {
            id: control
            Layout.fillWidth: true
            spacing: view.theme.unit
            LabelText {
                visible: !!setting.text
                Layout.preferredWidth: 130
                text: setting.text
                font.pixelSize: view.theme.button
                color: view.theme.muted
            }
        }
        Problem {
            objectName: "problem-" + setting.name
            text: view.settingProblems[setting.name] ?? ""
        }
    }

    Flickable {
        id: body
        objectName: "accountsBody"
        anchors.fill: parent
        // The scroll bar takes the margin of the window.
        anchors.rightMargin: -view.theme.inset
        contentHeight: page.y + page.implicitHeight
        onContentHeightChanged: if (view.fresh) Qt.callLater(view.showFresh)
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        focus: true
        activeFocusOnTab: true
        Accessible.role: Accessible.StaticText
        Accessible.focusable: true
        Accessible.name: view.firstRun ? "Welcome" : "Accounts and settings"
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        ColumnLayout {
            id: page
            y: view.firstRun && !view.accounts.length ? Math.max(0, (body.height - implicitHeight) / 2) : 0
            width: view.width
            spacing: view.theme.gap

            ColumnLayout {
                objectName: "welcome"
                visible: view.firstRun
                Layout.alignment: Qt.AlignHCenter
                Layout.maximumWidth: 480
                Layout.topMargin: view.accounts.length ? view.theme.inset : 0
                Layout.bottomMargin: view.theme.unit
                spacing: view.theme.gap
                LabelText {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: "Welcome"
                    font.pixelSize: view.theme.heading
                    font.bold: true
                    color: view.theme.primary
                }
                LabelText {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignHCenter
                    text: "Sign in to Google, Microsoft, Nextcloud or another CalDAV server in the window of Online Accounts. Your calendars then appear here."
                    wrapMode: Text.Wrap
                }
            }

            Problem {
                objectName: "goaProblem"
                horizontalAlignment: view.firstRun ? Text.AlignHCenter : Text.AlignLeft
                text: view.goaProblem
                color: view.theme.warning
            }

            Heading {
                visible: edits.count > 0
                text: "Not sent"
            }
            Repeater {
                id: edits
                model: view.edits.length
                RowLayout {
                    id: edit
                    required property int index
                    readonly property var event: view.edits[index]?.event ?? null
                    readonly property var account: view.edits[index]?.account ?? null
                    readonly property var entry: event?.edit ?? null
                    readonly property string operation: entry?.operation_id ?? ""
                    readonly property bool asked: !!operation && view.asking === operation
                    objectName: "edit-" + operation
                    Layout.fillWidth: true
                    spacing: view.theme.unit
                    Rectangle {
                        Layout.fillHeight: true
                        implicitWidth: view.theme.bar
                        color: edit.event?.color ?? "transparent"
                    }
                    AbstractButton {
                        id: opener
                        objectName: "open-" + edit.operation
                        Layout.fillWidth: true
                        leftPadding: view.theme.unit
                        hoverEnabled: true
                        focusPolicy: Qt.StrongFocus
                        Accessible.name: texts.title + ", " + texts.remark
                        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
                        onClicked: view.eventOpened(edit.event)
                        contentItem: ColumnLayout {
                            id: texts
                            readonly property string title: edit.event ? Words.title(edit.event) : ""
                            readonly property string remark: [Words.editText(edit.entry),
                                edit.account?.state === "removed" ? edit.account.label + " was removed" : edit.account?.state === "off" ? edit.account.label + " is switched off"
                                    : edit.entry?.message].filter(Boolean).join(". ")
                            spacing: 0
                            LabelText {
                                Layout.fillWidth: true
                                text: texts.title
                                color: opener.hovered || opener.visualFocus ? view.theme.primary : view.theme.ink
                            }
                            LabelText {
                                Layout.fillWidth: true
                                text: texts.remark
                                font.pixelSize: view.theme.small
                                color: edit.entry?.state === "failed" ? view.theme.error : edit.entry?.state === "conflict" ? view.theme.warning : view.theme.muted
                            }
                        }
                        background: null
                    }
                    Question {
                        objectName: "ask-" + edit.operation
                        Layout.fillWidth: false
                        text: edit.asked ? Words.discardText(edit.event.edit) : ""
                        answers: edit.asked ? [{value: "", text: "Cancel"}, {value: "discard", text: "Discard"}] : []
                        onAnswered: value => {
                            view.asking = ""
                            body.forceActiveFocus()
                            if (value) view.discardRequested(edit.event)
                        }
                    }
                    ActionButton {
                        objectName: "discard-" + edit.operation
                        visible: !edit.asked && edit.entry?.state !== "conflict" && edit.entry?.state !== "sending"
                        outlined: true
                        text: "Discard"
                        onClicked: view.asking = edit.operation
                    }
                    ActionButton {
                        objectName: "send-" + edit.operation
                        visible: !edit.asked && edit.account?.state === "active" && Words.canSend(edit.entry)
                        outlined: true
                        selected: true
                        text: "Send"
                        onClicked: view.sendRequested(edit.event)
                    }
                    ActionButton {
                        objectName: "settle-" + edit.operation
                        visible: edit.entry?.state === "conflict"
                        outlined: true
                        text: "Open"
                        onClicked: view.eventOpened(edit.event)
                    }
                }
            }

            Heading {
                visible: !view.firstRun
                text: "Accounts"
            }
            Repeater {
                model: view.accounts.length
                RowLayout {
                    id: row
                    required property int index
                    readonly property var account: view.accounts[index] ?? null
                    readonly property string name: account?.account ?? ""
                    readonly property bool active: account?.state === "active"
                    readonly property bool on: view.wishes[name] ?? (!!account && account.state !== "off")
                    readonly property var calendars: active && on ? view.calendars.filter(each => each.account === name) : []
                    objectName: "account-" + name
                    Layout.fillWidth: true
                    spacing: view.theme.gap
                    Rectangle {
                        Layout.fillHeight: true
                        implicitWidth: view.theme.bar
                        color: row.account?.color ?? "transparent"
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: view.theme.gap
                            Option {
                                objectName: "switch-" + row.name
                                visible: row.account?.state !== "removed"
                                Layout.fillWidth: true
                                text: row.account?.label ?? ""
                                font.pixelSize: view.theme.body
                                checked: row.on
                                onClicked: view.accountSwitched(row.name, !row.on)
                            }
                            LabelText {
                                visible: row.account?.state === "removed"
                                Layout.fillWidth: true
                                Layout.preferredHeight: view.theme.control
                                text: row.account?.label ?? ""
                            }
                            ActionButton {
                                objectName: "online-" + row.name
                                visible: row.active && !!row.account?.attention || row.account?.state === "off_in_goa"
                                outlined: true
                                selected: true
                                text: row.active ? "Sign in again" : "Open Online Accounts"
                                onClicked: view.accountsRequested()
                            }
                        }
                        LabelText {
                            objectName: "state-" + row.name
                            Layout.fillWidth: true
                            Layout.leftMargin: row.account?.state === "removed" ? 0 : 20 + view.theme.gap
                            text: row.account ? Words.PROVIDERS[row.account.provider] + ", " + Words.accountState(row.account, view.syncing, view.today) : ""
                            wrapMode: Text.Wrap
                            font.pixelSize: view.theme.small
                            color: row.active && (row.account.attention || row.account.problem) ? view.theme.warning : view.theme.muted
                        }
                        GridLayout {
                            visible: row.calendars.length > 0
                            Layout.fillWidth: true
                            Layout.leftMargin: 20 + view.theme.gap
                            columns: 2
                            uniformCellWidths: true
                            columnSpacing: view.theme.gap
                            rowSpacing: 0
                            Repeater {
                                model: row.calendars.length
                                Option {
                                    required property int index
                                    readonly property var calendar: row.calendars[index] ?? null
                                    readonly property string name: calendar?.calendar ?? ""
                                    objectName: "show-" + name
                                    Layout.fillWidth: true
                                    text: (calendar?.name ?? "") + (calendar && !calendar.writable ? "  (read only)" : "")
                                    checked: view.wishes[name] ?? calendar?.visible ?? false
                                    onClicked: view.calendarSwitched(name, !checked)
                                }
                            }
                        }
                    }
                }
            }
            LabelText {
                visible: !view.firstRun && !view.accounts.length
                text: "No account yet"
            }
            // After the first account, so that the first page has one thing to do.
            Installation {
                name: "welcome-install"
                visible: view.firstRun && view.accounts.length > 0 && (!view.installed || view.justInstalled)
                Layout.topMargin: view.theme.unit
            }
            RowLayout {
                Layout.alignment: view.firstRun ? Qt.AlignHCenter : Qt.AlignLeft
                Layout.topMargin: view.firstRun ? view.theme.unit : 0
                spacing: view.theme.unit
                ActionButton {
                    objectName: "add-account"
                    outlined: true
                    selected: view.firstRun && !view.accounts.length
                    text: "Add account"
                    onClicked: view.accountsRequested()
                }
                ActionButton {
                    objectName: "continue"
                    visible: view.firstRun && view.accounts.length > 0
                    outlined: true
                    selected: true
                    text: "Continue"
                    onClicked: view.finished()
                }
            }
            Problem {
                objectName: "addProblem"
                horizontalAlignment: view.firstRun ? Text.AlignHCenter : Text.AlignLeft
                text: view.addProblem
            }

            Rectangle {
                visible: !view.firstRun
                Layout.fillWidth: true
                Layout.topMargin: view.theme.unit
                implicitHeight: 1
                color: view.theme.line
            }
            ColumnLayout {
                objectName: "settingsList"
                enabled: view.ready
                visible: !view.firstRun
                Layout.fillWidth: true
                spacing: view.theme.unit
                Heading { text: "Settings" }
                Setting {
                    name: "default_calendar"
                    text: "New events in"
                    visible: view.writable.length > 0
                    Picker {
                        objectName: "default-calendar"
                        Layout.fillWidth: true
                        options: view.writable.map(each => ({value: each.calendar, text: Words.placeText(each.name,
                            view.accounts.find(account => account.account === each.account).label)}))
                        value: options.some(each => each.value === view.settings.default_calendar) ? view.settings.default_calendar : view.defaultCalendar
                        Accessible.name: "New events in"
                        onChosen: value => view.settingChanged("default_calendar", value)
                    }
                }
                Setting {
                    name: "first_weekday"
                    text: "Week starts on"
                    Choice {
                        objectName: "first-weekday"
                        options: [{value: "monday", text: "Monday"}, {value: "sunday", text: "Sunday"}]
                        value: view.settings.first_weekday
                        onChosen: value => view.settingChanged("first_weekday", value)
                    }
                    Item { Layout.fillWidth: true }
                }
                Setting {
                    name: "background_sync"
                    Option {
                        objectName: "background-sync"
                        Layout.fillWidth: true
                        text: "Sync in the background while the window is closed"
                        checked: view.settings.background_sync ?? false
                        onClicked: view.settingChanged("background_sync", !checked)
                    }
                }
                Setting {
                    name: "reminders"
                    Option {
                        objectName: "reminders"
                        Layout.fillWidth: true
                        text: "Show reminders"
                        checked: view.settings.reminders ?? false
                        onClicked: view.settingChanged("reminders", !checked)
                    }
                }
                Installation {
                    objectName: "notInstalled"
                    name: "install"
                    visible: !view.installed || view.justInstalled
                }
            }
        }
    }
}
