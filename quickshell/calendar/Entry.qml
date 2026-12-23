import QtQuick
import QtQuick.Controls.Basic

TextField {
    id: field
    readonly property Theme theme: Theme {}
    property bool invalid: false
    implicitHeight: theme.field
    leftPadding: 10
    color: enabled ? theme.ink : theme.disabled
    font.family: theme.face
    font.pixelSize: theme.body
    placeholderTextColor: theme.muted
    selectByMouse: true
    selectionColor: theme.primary
    selectedTextColor: theme.surface
    background: Rectangle {
        radius: field.theme.unit
        color: "transparent"
        border.color: field.invalid ? field.theme.error : field.activeFocus ? field.theme.primary : field.theme.line
    }
}
