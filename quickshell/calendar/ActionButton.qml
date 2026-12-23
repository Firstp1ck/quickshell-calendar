import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control
    readonly property Theme theme: Theme {}
    property bool selected: false
    property bool outlined: false
    property string hint: text
    property bool symbol: false
    property int symbolSize: theme.heading
    implicitHeight: theme.control
    implicitWidth: Math.max(34, contentItem.implicitWidth + (symbol ? 16 : 24))
    padding: 0
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.name: hint
    // Whether Enter presses a button depends on the desktop, and a held key must not press twice.
    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    ToolTip.visible: hovered && hint !== text
    ToolTip.delay: 500
    ToolTip.text: hint
    contentItem: LabelText {
        text: control.text
        horizontalAlignment: Text.AlignHCenter
        font.bold: true
        font.pixelSize: control.symbol ? control.symbolSize : control.theme.button
        color: !control.enabled ? control.theme.disabled
            : control.selected || control.hovered ? control.theme.primary : control.theme.ink
    }
    background: Rectangle {
        radius: control.theme.unit
        color: control.down ? control.theme.line : control.hovered ? control.theme.hover
            : control.selected ? control.theme.selection : "transparent"
        border.color: control.visualFocus ? control.theme.primary : control.outlined ? control.theme.line : "transparent"
    }
}
