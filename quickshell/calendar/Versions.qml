pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import "words.js" as Words

// Both versions of an event in conflict, side by side.
ColumnLayout {
    id: versions
    readonly property Theme theme: Theme {}
    property var event // with an edit that holds `theirs`
    readonly property bool deleting: event?.edit?.operation === "delete"
    // Keeping the user's version only sends what they changed, so everything else is already the other version.
    readonly property var theirs: event?.edit?.theirs ?? null
    readonly property var mine: {
        if (deleting || !theirs) return event
        const times = ["all_day", "start_date", "start_time", "end_date", "end_time"]
        const result = Object.assign({}, theirs)
        for (const name of [].concat(...event.edit.changed.map(each => each === "times" ? times : [each]))) result[name] = event[name]
        return result
    }
    readonly property var rows: {
        if (!theirs) return []
        const list = []
        const add = (name, value) => {
            const pair = [mine, theirs].map(value)
            if (pair[0] || pair[1]) list.push({name: name, mine: pair[0], theirs: pair[1], differs: pair[0] !== pair[1]})
        }
        add("Title", Words.title)
        add("When", Words.eventTime)
        add("Where", each => each.location)
        add("Reminder", each => each.reminders === null || each.reminders.length ? Words.reminderText(each.reminders, each.all_day) : "")
        add("Notes", each => each.notes)
        return list
    }
    spacing: theme.gap

    component Cell: LabelText {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        Layout.alignment: Qt.AlignTop
        wrapMode: Text.Wrap
        font.pixelSize: versions.theme.button
    }
    component Row: RowLayout {
        id: row
        property string name
        property string yours
        property string other
        property bool marked: false
        property color tone: marked ? versions.theme.warning : versions.theme.muted
        property color ink: marked ? versions.theme.ink : versions.theme.muted
        Layout.fillWidth: true
        spacing: versions.theme.inset
        LabelText {
            Layout.preferredWidth: versions.theme.label
            Layout.alignment: Qt.AlignTop
            text: row.name
            font.pixelSize: versions.theme.button
            color: row.tone
        }
        Cell { text: row.yours; color: row.ink; objectName: "mine-" + row.name.toLowerCase() }
        Cell { text: row.other; color: row.ink; objectName: "theirs-" + row.name.toLowerCase() }
    }

    Row {
        yours: versions.deleting ? "When you deleted it" : "Yours"
        other: versions.deleting ? "Now" : "Theirs"
        ink: versions.theme.primary
    }
    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: versions.theme.line }
    Repeater {
        model: versions.rows
        Row {
            required property var modelData
            objectName: "version-" + modelData.name.toLowerCase()
            name: modelData.name
            yours: modelData.mine || "–"
            other: modelData.theirs || "–"
            marked: modelData.differs
            Accessible.role: Accessible.Row
            Accessible.name: name + (marked ? ", different: " : ": ") + yours + (marked ? " / " + other : "")
        }
    }
}
