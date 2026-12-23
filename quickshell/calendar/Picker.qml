pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// One value from a list. The owner sets `value` when `chosen` arrives.
ComboBox {
    id: picker
    readonly property Theme theme: Theme {}
    property var options: [] // [{value, text}]
    property var value
    property bool invalid: false
    signal chosen(var value)
    // Values can be lists, which are only equal by their text.
    readonly property int place: options.findIndex(each => JSON.stringify(each.value) === JSON.stringify(value))
    model: options
    textRole: "text"
    // New options reset currentIndex, so the text comes from the value.
    displayText: options[place]?.text ?? ""
    onPlaceChanged: currentIndex = place
    onModelChanged: currentIndex = place
    onActivated: index => {
        chosen(options[index].value)
        currentIndex = place
    }
    implicitHeight: theme.field
    font.family: theme.face
    font.pixelSize: theme.button
    contentItem: LabelText {
        leftPadding: 10
        rightPadding: 30
        text: picker.displayText
        font: picker.font
        color: picker.enabled ? picker.theme.ink : picker.theme.disabled
    }
    indicator: LabelText {
        x: picker.width - width - 12
        anchors.verticalCenter: parent.verticalCenter
        text: "\uf078"
        font.pixelSize: picker.theme.tiny
        color: picker.theme.muted
    }
    background: Rectangle {
        radius: picker.theme.unit
        color: picker.hovered ? picker.theme.hover : "transparent"
        border.color: picker.invalid ? picker.theme.error : picker.visualFocus || picker.popup.visible ? picker.theme.primary : picker.theme.line
    }
    delegate: ItemDelegate {
        id: option
        required property var modelData
        required property int index
        width: ListView.view.width
        implicitHeight: 28
        leftPadding: 10
        highlighted: picker.highlightedIndex === index
        Accessible.name: modelData.text
        contentItem: LabelText {
            text: option.modelData.text
            font: picker.font
            color: option.highlighted ? picker.theme.primary : picker.theme.ink
        }
        background: Rectangle {
            radius: picker.theme.unit
            color: option.highlighted ? picker.theme.hover : "transparent"
        }
    }
    popup: Popup {
        onAboutToShow: picker.currentIndex = picker.place
        y: picker.height + 2
        width: picker.width
        padding: 4
        margins: picker.theme.unit
        contentItem: ListView {
            implicitHeight: contentHeight
            model: picker.popup.visible ? picker.delegateModel : null
            currentIndex: picker.highlightedIndex
            boundsBehavior: Flickable.StopAtBounds
            clip: true
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
        }
        background: Rectangle {
            radius: picker.theme.unit
            color: picker.theme.surface
            border.color: picker.theme.line
        }
    }
}
