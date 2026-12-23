import QtQuick

QtObject {
    readonly property color surface: "#11111b"
    readonly property color primary: "#96d8ff"
    readonly property color ink: "#cdd6f4"
    readonly property color muted: "#a6adc8"
    readonly property color warning: "#f9e2af"
    readonly property color error: "#ff7b92"
    readonly property color hover: "#122646"
    readonly property color selection: Qt.alpha(primary, 0.12)
    readonly property color line: Qt.alpha(primary, 0.22)
    readonly property color disabled: Qt.alpha(muted, 0.5)
    readonly property color grid: Qt.alpha(primary, 0.1)
    readonly property string face: "JetBrainsMono Nerd Font"
    readonly property int unit: 6
    readonly property int radius: 10
    readonly property int inset: 16
    readonly property int small: 12
    readonly property int button: 13
    readonly property int body: 14
    readonly property int heading: 17
    readonly property int tiny: 11
    readonly property int control: 32
    readonly property int field: 34 // a text field or a list to pick from
    readonly property int label: 80 // the names in front of facts and fields
    readonly property int strip: 24 // the status line and the row of weekday names
    readonly property int gap: 10
    readonly property size window: Qt.size(860, 640)
    readonly property size smallestWindow: Qt.size(680, 500)
    readonly property int bar: 3 // the account color beside an event
    readonly property int row: 19 // one line of event text
    readonly property int hour: 44
    readonly property int gutter: 54
    readonly property int narrow: 48 // an event block below this width has no room for a time
    readonly property int wide: 120 // and from this width it also has room for the end

    function tint(accountColor) { return Qt.alpha(accountColor, 0.32) }
}
