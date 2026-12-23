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
    readonly property string face: "JetBrainsMono Nerd Font"
    readonly property int unit: 6
    readonly property int radius: 10
    readonly property int inset: 16
    readonly property int small: 12
    readonly property int button: 13
    readonly property int body: 14
    readonly property int heading: 17
}
