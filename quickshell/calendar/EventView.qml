pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "words.js" as Words

// One event, read-only.
FocusScope {
    id: view
    readonly property Theme theme: Theme {}
    property var event: null
    property string calendarName
    property string accountLabel
    signal editRequested(var event)
    signal deleteRequested(var event)
    signal linkRequested(var event)

    onEventChanged: if (!event) body.contentY = 0
    function scroll(by) {
        body.contentY = Math.max(0, Math.min(body.contentHeight - body.height, body.contentY + by * theme.hour))
    }

    component Fact: RowLayout {
        id: fact
        property string name
        property string value
        visible: !!value
        spacing: view.theme.inset
        Layout.fillWidth: true
        LabelText {
            Layout.preferredWidth: 80
            Layout.alignment: Qt.AlignTop
            text: fact.name
            font.pixelSize: view.theme.button
            color: view.theme.muted
        }
        LabelText {
            objectName: "fact-" + fact.name.toLowerCase()
            Layout.fillWidth: true
            text: fact.value
            wrapMode: Text.Wrap
        }
    }
    component Remark: Rectangle {
        id: remark
        property string symbol
        property string text
        property color tone: view.theme.muted
        visible: !!text
        Layout.fillWidth: true
        implicitHeight: remarkText.implicitHeight + 16
        radius: view.theme.unit
        color: "transparent"
        border.color: Qt.alpha(tone, 0.5)
        LabelText {
            x: 10
            y: 8
            text: remark.symbol
            color: remark.tone
        }
        LabelText {
            id: remarkText
            x: 34
            y: 8
            width: parent.width - x - 10
            text: remark.text
            wrapMode: Text.Wrap
            font.pixelSize: view.theme.button
        }
    }

    Flickable {
        id: body
        objectName: "body"
        anchors.top: parent.top
        anchors.bottom: actions.top
        anchors.bottomMargin: view.theme.unit
        width: parent.width
        contentHeight: facts.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        focus: true
        activeFocusOnTab: contentHeight > height
        Accessible.role: Accessible.StaticText
        Accessible.focusable: true
        Accessible.name: view.event ? Words.spoken(view.event) : ""
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        ColumnLayout {
            id: facts
            width: body.width - view.theme.inset
            spacing: 12
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Rectangle {
                    Layout.fillHeight: true
                    implicitWidth: view.theme.bar
                    color: view.event?.color ?? "transparent"
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 4
                    LabelText {
                        objectName: "title"
                        Layout.fillWidth: true
                        text: view.event ? Words.title(view.event) : ""
                        wrapMode: Text.Wrap
                        font.pixelSize: view.theme.heading
                        font.bold: true
                        font.strikeout: view.event?.edit?.operation === "delete"
                        color: view.theme.primary
                    }
                    LabelText {
                        objectName: "time"
                        Layout.fillWidth: true
                        text: view.event ? Words.eventTime(view.event) : ""
                        wrapMode: Text.Wrap
                    }
                }
            }
            Remark {
                objectName: "edit"
                symbol: Words.EDITS[view.event?.edit?.state]?.symbol ?? ""
                text: [Words.editText(view.event?.edit), view.event?.edit?.message].filter(Boolean).join(". ")
                tone: view.event?.edit?.state === "failed" ? view.theme.error
                    : view.event?.edit?.state === "conflict" ? view.theme.warning : view.theme.primary
            }
            Remark {
                objectName: "viewOnly"
                symbol: "\uf023"
                text: view.event?.view_only?.message ?? ""
            }
            Fact { name: "Where"; value: view.event?.location ?? "" }
            Fact { name: "Repeats"; value: view.event ? Words.repeatText(view.event) : "" }
            Fact { name: "Calendar"; value: [view.calendarName, view.accountLabel].filter(Boolean).join("  /  ") }
            Fact { name: "From"; value: view.event?.organizer ?? "" }
            Fact { name: "Guests"; value: view.event?.guests ? Words.count(view.event.guests, "person invited", "people invited") : "" }
            Fact { name: "Notes"; value: view.event?.notes ?? "" }
            Remark {
                objectName: "notesViewOnly"
                symbol: "\uf023"
                text: view.event?.view_only ? "" : view.event?.notes_view_only?.message ?? ""
            }
        }
    }
    RowLayout {
        id: actions
        readonly property bool changeable: !!view.event && Words.canChange(view.event)
        anchors.bottom: parent.bottom
        width: parent.width
        spacing: view.theme.unit
        ActionButton {
            objectName: "browser"
            visible: !!view.event?.link
            outlined: true
            text: "Open in browser"
            onClicked: view.linkRequested(view.event)
        }
        Item { Layout.fillWidth: true }
        ActionButton {
            objectName: "delete"
            visible: actions.changeable
            outlined: true
            text: "Delete"
            onClicked: view.deleteRequested(view.event)
        }
        ActionButton {
            objectName: "edit-button"
            visible: actions.changeable
            outlined: true
            selected: true
            text: "Edit"
            onClicked: view.editRequested(view.event)
        }
    }
}
