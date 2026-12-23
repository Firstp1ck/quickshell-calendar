import QtQuick
import QtQuick.Controls.Basic

// Something that is on or off. The owner sets `checked` when `clicked` arrives.
CheckBox {
    id: option
    readonly property Theme theme: Theme {}
    nextCheckState: () => checkState
    implicitHeight: theme.control
    padding: 0
    spacing: theme.gap
    hoverEnabled: true
    font.family: theme.face
    font.pixelSize: theme.button
    indicator: Rectangle {
        y: (option.height - height) / 2
        implicitWidth: 20
        implicitHeight: 20
        radius: option.theme.unit
        color: option.down ? option.theme.line : option.hovered ? option.theme.hover : option.checked ? option.theme.selection : "transparent"
        border.color: option.visualFocus ? option.theme.primary : option.theme.line
        LabelText {
            anchors.centerIn: parent
            visible: option.checked
            text: "\uf00c"
            font.pixelSize: option.theme.small
            color: option.enabled ? option.theme.primary : option.theme.disabled
        }
    }
    contentItem: LabelText {
        leftPadding: option.indicator.width + option.spacing
        text: option.text
        font: option.font
        color: !option.enabled ? option.theme.disabled : option.hovered ? option.theme.primary : option.theme.ink
    }
}
