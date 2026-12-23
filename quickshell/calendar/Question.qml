pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// A question in place of the buttons at the bottom of a page. The first answer is the harmless one and has the focus.
RowLayout {
    id: question
    readonly property Theme theme: Theme {}
    property string text
    property var answers: [] // [{value, text}]
    signal answered(var value)
    visible: !!text
    spacing: theme.unit
    onVisibleChanged: Qt.callLater(question.focusFirst)
    onAnswersChanged: Qt.callLater(question.focusFirst)
    function focusFirst() {
        if (visible) buttons.itemAt(0)?.forceActiveFocus(Qt.TabFocusReason)
    }

    LabelText {
        objectName: "question"
        Layout.fillWidth: true
        Layout.rightMargin: question.theme.unit
        text: question.text
        wrapMode: Text.Wrap
        font.pixelSize: question.theme.button
        Accessible.role: Accessible.AlertMessage
        Accessible.name: text
    }
    Repeater {
        id: buttons
        model: question.answers
        ActionButton {
            required property var modelData
            objectName: "answer-" + modelData.value
            outlined: true
            text: modelData.text
            onClicked: question.answered(modelData.value)
        }
    }
}
