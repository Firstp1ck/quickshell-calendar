pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "layout.js" as Days
import "words.js" as Words

// The draft of one event. The owner opens it, stores what `saveRequested` holds, and answers with failed().
FocusScope {
    id: editor
    readonly property Theme theme: Theme {}
    property var calendars: []
    property var accounts: []
    property bool ready: true // the helper can take a save
    property string today

    property var seen: null // the event as it was opened, or null for a new one
    property string scope: "event"
    property string calendar
    property string operationId
    property bool saving: false
    property bool replaces: false // the opened event was not found, so saving makes a new one
    property bool asking: false // whether to throw the draft away
    property string problem
    property string problemField
    property string started // the draft as it was opened
    property var shownTexts: ({})

    property bool allDay: false
    property var every: null
    property var reminders: null
    property var start: ({day: "", time: ""}) // the last usable start, from which the end follows
    signal saveRequested(var message)
    signal closed()

    readonly property bool isNew: !seen || seen.edit?.operation === "create"
    readonly property bool wholeSeries: scope === "series"
    readonly property var place: calendars.find(each => each.calendar === calendar) ?? null
    readonly property string provider: accounts.find(each => each.account === (seen?.account ?? place?.account))?.provider ?? ""
    readonly property bool dirty: current !== started
    readonly property string heading: wholeSeries ? "Edit series" : seen ? "Edit event" : "New event"
    readonly property var changed: {
        if (!seen) return []
        const now = fields()
        const names = ["title", "location", "notes", "reminders"].filter(name => JSON.stringify(now[name]) !== JSON.stringify(seen[name]))
        if (["all_day", "start_date", "start_time", "end_date", "end_time"].some(name => now[name] !== seen[name])) names.push("times")
        return names
    }
    readonly property var warnings: {
        const list = []
        // Google does not tell guests about a reminder.
        if (changed.some(name => name !== "reminders" || provider !== "google")) list.push(Words.guestText(seen))
        if (changed.includes("notes") && seen.notes_formatted) list.push("Changed notes lose their formatting.")
        if (wholeSeries && changed.includes("times") && !Words.isCalDav(provider)) list.push("Dates you changed or deleted on their own come back with the new time.")
        if (wholeSeries && changed.includes("title") && provider === "google") list.push("Titles you changed on single dates are replaced.")
        return list.filter(Boolean)
    }
    // A new event starts with the calendar's default, which is none with CalDAV.
    readonly property var chosenReminders: reminders === null && Words.isCalDav(provider) ? [] : reminders
    readonly property var reminderOptions: {
        // Microsoft has no calendar default for an event that exists, and CalDAV has none at all.
        const values = provider === "google" || isNew && !Words.isCalDav(provider) ? [null, []] : [[]]
        for (const minutes of Words.REMINDERS) values.push([minutes])
        const own = seen?.reminders
        if (own !== undefined && !values.some(each => JSON.stringify(each) === JSON.stringify(own))) values.push(own)
        return values.map(each => ({value: each, text: Words.reminderText(each, allDay)}))
    }

    function newId() {
        return Array.from({length: 32}, () => Math.floor(Math.random() * 16).toString(16)).join("")
    }
    // `values` has the fields of an event object. `event` is the opened one, or null for a new event.
    function open(values, event, whole) {
        seen = event
        scope = whole ? "series" : "event"
        calendar = values.calendar ?? ""
        operationId = newId()
        saving = false
        replaces = false
        asking = false
        fail("", "")
        show(values)
        body.contentY = 0
    }
    function show(values) {
        shownTexts = {title: values.title, location: values.location, notes: values.notes}
        titleField.text = values.title
        titleField.cursorPosition = 0
        locationField.text = values.location
        locationField.cursorPosition = 0
        notesField.text = values.notes
        // A field can show a text in another way than it came, for example its line ends.
        typedTexts = texts()
        allDay = values.all_day
        startDay.text = Words.dayText(values.start_date)
        endDay.text = Words.dayText(values.end_date)
        startTime.text = values.start_time ?? "09:00"
        endTime.text = values.end_time ?? "10:00"
        every = values.repeat?.every ?? null
        untilDay.text = values.repeat?.until ? Words.dayText(values.repeat.until) : ""
        reminders = values.reminders
        start = {day: values.start_date, time: startTime.text}
        started = draft()
    }
    property var typedTexts: ({})
    function texts() {
        return {title: titleField.text, location: locationField.text, notes: notesField.text}
    }
    // Everything the user can change, as it is on screen.
    function draft() {
        return JSON.stringify([texts(), allDay, startDay.text, startTime.text, endDay.text, endTime.text, every,
            every ? untilDay.text : "", reminders, seen ? "" : calendar])
    }
    function fields() {
        const typed = texts()
        const text = name => typed[name] === typedTexts[name] ? shownTexts[name] : typed[name]
        const until = untilDay.text.trim()
        return {
            title: text("title"), location: text("location"), notes: text("notes"), all_day: allDay,
            start_date: Words.readDay(startDay.text, today), start_time: allDay ? null : Words.readTime(startTime.text),
            end_date: Words.readDay(endDay.text, today), end_time: allDay ? null : Words.readTime(endTime.text),
            repeat: every ? {every: every, until: until ? Words.readDay(until, today) : null} : null,
            reminders: chosenReminders
        }
    }
    // Make typed days and times uniform, and move the end along with the start.
    function settle() {
        for (const field of [startDay, endDay, untilDay]) {
            const day = Words.readDay(field.text, today)
            if (Words.isDay(day)) field.text = Words.dayText(day)
        }
        for (const field of [startTime, endTime]) field.text = Words.readTime(field.text)
        const day = Words.readDay(startDay.text, today)
        const endsOn = Words.readDay(endDay.text, today)
        if (!Words.isDay(day) || !Words.isTime(startTime.text)) return
        if (Words.isDay(endsOn) && Words.isTime(endTime.text)) {
            const end = Days.addMinutes(endsOn, endTime.text, Days.minutesBetween(start.day, start.time, day, startTime.text))
            // The dates of a whole series are not on screen and stay as they are.
            if (!wholeSeries || end.day === endsOn) {
                endDay.text = Words.dayText(end.day)
                endTime.text = end.time
            }
        }
        start = {day: day, time: startTime.text}
    }
    function setAllDay(on) {
        settle()
        const end = {start_date: start.day, end_date: Words.readDay(endDay.text, today), end_time: endTime.text}
        // An event that ends at midnight does not touch the next day.
        if (on && Words.isDay(end.end_date)) endDay.text = Words.dayText(Days.lastDay(end))
        allDay = on
        const ends = Words.readDay(endDay.text, today)
        if (on || !Words.isDay(ends) || !Words.isTime(endTime.text) || !Words.isTime(start.time)) return
        if (Days.minutesBetween(start.day, start.time, ends, endTime.text) >= 0) return
        const later = Days.addMinutes(start.day, start.time, 60)
        endDay.text = Words.dayText(later.day)
        endTime.text = later.time
    }
    function save() {
        settle()
        if (!ready || saving || seen && !dirty) return
        asking = false
        fail("", "")
        if (!seen && !place) {
            fail("Choose a calendar.", "calendar")
            calendarPicker.forceActiveFocus()
            return
        }
        saving = true
        saveRequested({operation_id: operationId, key: seen?.key ?? null, scope: scope, calendar: seen ? null : calendar,
            fields: fields(), seen: seen})
    }
    function fail(message, field) {
        problem = message
        problemField = field
    }
    // The helper did not store the draft.
    function failed(reply) {
        saving = false
        fail(reply.message, reply.field ?? "")
        // The locked form lost the focus.
        const inputs = {start_date: startDay, start_time: startTime, end_date: endDay, end_time: endTime, location: locationField, notes: notesField}
        const field = inputs[reply.field] ?? titleField
        field.forceActiveFocus()
        if (reply.code !== "not_found" || !seen || wholeSeries) return
        fail(Words.NOT_FOUND, "")
        if (!calendars.length) return
        // The draft can become a new event. Which other calendar takes it is the user's choice.
        calendar = place ? seen.calendar : ""
        seen = null
        replaces = true
        operationId = newId()
        fail(Words.NOT_FOUND + " Saving makes a new event.", "")
    }
    // The event changed while it was open. What the user did not touch takes the new values.
    function rebase(event) {
        const mine = fields()
        const values = Object.assign({}, event)
        for (const name of changed) {
            const parts = name === "times" ? ["all_day", "start_date", "start_time", "end_date", "end_time"] : [name]
            for (const part of parts) values[part] = mine[part]
        }
        seen = event
        show(event)
        const before = started
        show(values)
        started = before
        fail("This event changed in the meantime. Check it and save again.", "")
    }
    function focusTitle() {
        titleField.forceActiveFocus()
    }
    function back() {
        if (!asking) {
            leave()
            return
        }
        asking = false
        focusTitle()
    }
    // Every way out asks before a changed draft is lost. A save without an answer may have been stored, so it is waited for.
    function leave() {
        if (saving) return
        if (dirty) asking = true
        else closed()
    }
    function reveal(item) {
        const top = item.mapToItem(form, 0, 0).y
        // A long text follows its own cursor.
        const from = item === notesField ? top + notesField.cursorRectangle.y : top
        const height = item === notesField ? notesField.cursorRectangle.height + theme.unit : item.height
        body.contentY = Math.max(0, Math.min(body.contentHeight - body.height,
            Math.max(from + height + theme.unit - body.height, Math.min(body.contentY, from - theme.unit))))
    }
    function isInside(item) {
        for (let each = item; each; each = each.parent) if (each === form) return true
        return false
    }
    readonly property Item focused: Window.activeFocusItem
    onFocusedChanged: if (activeFocus && isInside(focused)) reveal(focused)
    // A changed draft may no longer have the problem.
    readonly property string current: draft()
    onCurrentChanged: fail("", "")

    component Line: ColumnLayout {
        id: line
        property string name
        property var names: [] // the protocol fields in this line
        property string remark
        readonly property bool failed: names.includes(editor.problemField)
        default property alias content: row.data
        Layout.fillWidth: true
        spacing: 2
        RowLayout {
            id: row
            Layout.fillWidth: true
            spacing: editor.theme.unit
            LabelText {
                Layout.preferredWidth: editor.theme.label
                Layout.preferredHeight: editor.theme.field
                Layout.rightMargin: editor.theme.gap
                Layout.alignment: Qt.AlignTop
                text: line.name
                font.pixelSize: editor.theme.button
                color: editor.theme.muted
            }
        }
        LabelText {
            objectName: "remark-" + line.name.toLowerCase()
            visible: !!text
            Layout.fillWidth: true
            Layout.leftMargin: editor.theme.label + editor.theme.gap + editor.theme.unit
            text: line.failed ? editor.problem : line.remark
            wrapMode: Text.Wrap
            font.pixelSize: editor.theme.small
            color: line.failed ? editor.theme.error : editor.theme.muted
        }
    }
    component DayField: Entry {
        Layout.preferredWidth: 112
        invalid: false
        onEditingFinished: editor.settle()
        function step(by) {
            const day = Words.readDay(text, editor.today)
            if (Words.isDay(day)) text = Words.dayText(Days.addDays(day, by))
            editor.settle()
        }
        Keys.onUpPressed: step(1)
        Keys.onDownPressed: step(-1)
    }
    component TimeField: Entry {
        Layout.preferredWidth: 64
        onEditingFinished: editor.settle()
        function step(by) {
            const time = Words.readTime(text)
            if (Words.isTime(time)) text = Days.addMinutes("2000-01-01", time, by * 15).time
            editor.settle()
        }
        Keys.onUpPressed: step(1)
        Keys.onDownPressed: step(-1)
    }

    Flickable {
        id: body
        objectName: "form"
        anchors.top: parent.top
        anchors.bottom: footer.top
        anchors.bottomMargin: editor.theme.unit
        // The scroll bar takes the margin of the window.
        width: parent.width + editor.theme.inset
        contentHeight: form.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        ColumnLayout {
            id: form
            width: editor.width
            enabled: !editor.saving
            spacing: editor.theme.gap

            RowLayout {
                Layout.fillWidth: true
                spacing: editor.theme.gap
                Rectangle {
                    Layout.fillHeight: true
                    implicitWidth: editor.theme.bar
                    color: editor.seen?.color ?? editor.place?.color ?? "transparent"
                }
                Entry {
                    id: titleField
                    objectName: "edit-title"
                    Layout.fillWidth: true
                    focus: true
                    placeholderText: "Title"
                    font.pixelSize: editor.theme.heading
                    invalid: editor.problemField === "title"
                    Accessible.name: "Title"
                }
            }
            Line {
                name: editor.wholeSeries ? "Time" : "When"
                names: ["all_day", "start_date", "start_time", "end_date", "end_time"]
                visible: !(editor.wholeSeries && editor.allDay)
                DayField {
                    id: startDay
                    objectName: "start-day"
                    visible: !editor.wholeSeries
                    invalid: editor.problemField === "start_date"
                    Accessible.name: "First day"
                }
                TimeField {
                    id: startTime
                    objectName: "start-time"
                    visible: !editor.allDay
                    invalid: editor.problemField === "start_time"
                    Accessible.name: "Start time"
                }
                LabelText { text: "–"; color: editor.theme.muted }
                DayField {
                    id: endDay
                    objectName: "end-day"
                    visible: !editor.wholeSeries
                    invalid: editor.problemField === "end_date"
                    Accessible.name: "Last day"
                }
                TimeField {
                    id: endTime
                    objectName: "end-time"
                    visible: !editor.allDay
                    invalid: editor.problemField === "end_time"
                    Accessible.name: "End time"
                }
                Item { Layout.fillWidth: true }
                ActionButton {
                    objectName: "all-day"
                    visible: !editor.wholeSeries
                    implicitHeight: editor.theme.field
                    outlined: true
                    selected: editor.allDay
                    text: "All day"
                    Accessible.role: Accessible.CheckBox
                    Accessible.checked: selected
                    onClicked: editor.setAllDay(!editor.allDay)
                }
            }
            Line {
                name: "Repeats"
                names: ["repeat"]
                visible: editor.isNew
                Picker {
                    objectName: "repeat"
                    Layout.preferredWidth: 290
                    options: [{value: null, text: "Never"}].concat(Object.keys(Words.REPEATS).map(each => ({value: each, text: Words.REPEATS[each]})))
                    value: editor.every
                    invalid: editor.problemField === "repeat" && !untilDay.visible
                    Accessible.name: "Repeats"
                    onChosen: value => editor.every = value
                }
                LabelText {
                    visible: untilDay.visible
                    Layout.leftMargin: editor.theme.unit
                    text: "until"
                    font.pixelSize: editor.theme.button
                    color: editor.theme.muted
                }
                DayField {
                    id: untilDay
                    objectName: "until"
                    visible: !!editor.every
                    placeholderText: "forever"
                    invalid: editor.problemField === "repeat"
                    Accessible.name: "Last day of the series, or empty"
                }
                Item { Layout.fillWidth: true }
            }
            Line {
                name: "Reminder"
                names: ["reminders"]
                Picker {
                    objectName: "reminder"
                    Layout.preferredWidth: 290
                    options: editor.reminderOptions
                    value: editor.chosenReminders
                    invalid: editor.problemField === "reminders"
                    Accessible.name: "Reminder"
                    onChosen: value => editor.reminders = value
                }
                Item { Layout.fillWidth: true }
            }
            Line {
                name: "Calendar"
                names: ["calendar"]
                visible: !editor.seen
                Picker {
                    id: calendarPicker
                    objectName: "calendar"
                    Layout.fillWidth: true
                    options: editor.calendars.map(each => ({value: each.calendar, text: Words.placeText(each.name,
                        editor.accounts.find(account => account.account === each.account)?.label)}))
                    value: editor.calendar
                    invalid: editor.problemField === "calendar"
                    Accessible.name: "Calendar"
                    onChosen: value => editor.calendar = value
                }
            }
            Line {
                name: "Where"
                names: ["location"]
                Entry {
                    id: locationField
                    objectName: "edit-location"
                    Layout.fillWidth: true
                    invalid: editor.problemField === "location"
                    Accessible.name: "Where"
                }
            }
            Line {
                name: "Notes"
                names: ["notes"]
                remark: editor.seen?.notes_view_only?.message ?? ""
                TextArea {
                    id: notesField
                    objectName: "edit-notes"
                    Layout.fillWidth: true
                    Layout.minimumHeight: 74
                    enabled: !editor.seen?.notes_view_only
                    textFormat: TextEdit.PlainText
                    wrapMode: TextEdit.Wrap
                    leftPadding: 10
                    rightPadding: 10
                    topPadding: 7
                    bottomPadding: 7
                    color: enabled ? editor.theme.ink : editor.theme.muted
                    font.family: editor.theme.face
                    font.pixelSize: editor.theme.body
                    selectByMouse: true
                    selectionColor: editor.theme.primary
                    selectedTextColor: editor.theme.surface
                    Accessible.name: "Notes"
                    // Tab goes on to the next field, as everywhere in this form.
                    KeyNavigation.priority: KeyNavigation.BeforeItem
                    KeyNavigation.tab: saveButton
                    KeyNavigation.backtab: locationField
                    onCursorRectangleChanged: if (activeFocus) editor.reveal(notesField)
                    background: Rectangle {
                        radius: editor.theme.unit
                        color: "transparent"
                        border.color: editor.problemField === "notes" ? editor.theme.error
                            : notesField.activeFocus ? editor.theme.primary : editor.theme.line
                    }
                }
            }
        }
    }
    Item {
        id: footer
        anchors.bottom: parent.bottom
        width: parent.width
        height: Math.max(editor.asking ? question.implicitHeight : messages.implicitHeight, editor.theme.control)
        Question {
            id: question
            anchors.fill: parent
            text: editor.asking ? "Throw your changes away?" : ""
            answers: [{value: "keep", text: "Keep editing"}, {value: "discard", text: "Discard"}]
            onAnswered: value => {
                if (value === "discard") editor.closed()
                else editor.back()
            }
        }
        RowLayout {
            anchors.fill: parent
            visible: !editor.asking
            spacing: editor.theme.gap
            ColumnLayout {
                id: messages
                Layout.fillWidth: true
                spacing: 2
                component Message: LabelText {
                    visible: !!text
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    font.pixelSize: editor.theme.small
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
                Message {
                    objectName: "remarks"
                    // A problem with a field that is not on this page is shown here too.
                    readonly property var fields: ["all_day", "start_date", "start_time", "end_date", "end_time", "repeat",
                        "reminders", "location", "notes"].concat(editor.seen ? [] : ["calendar"])
                    text: fields.includes(editor.problemField) ? "" : editor.problem
                    color: editor.theme.error
                }
                Message {
                    objectName: "warnings"
                    text: editor.warnings.join(" ")
                    color: editor.theme.warning
                }
            }
            ActionButton {
                id: saveButton
                objectName: "save"
                Layout.alignment: Qt.AlignBottom
                enabled: editor.ready && !editor.saving && (!editor.seen || editor.dirty)
                outlined: true
                selected: true
                text: editor.saving ? "Saving…" : editor.replaces ? "Save as new event" : "Save"
                hint: "Save (Ctrl+S)"
                onClicked: editor.save()
            }
        }
    }
}
