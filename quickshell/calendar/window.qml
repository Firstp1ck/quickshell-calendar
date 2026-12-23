//@ pragma AppId quickshell.calendar.window
import QtQuick
import Quickshell
import Quickshell.Io

FloatingWindow {
    id: window
    title: "Calendar"
    visible: true
    implicitWidth: app.theme.window.width
    implicitHeight: app.theme.window.height
    minimumSize: app.theme.smallestWindow
    color: app.color
    // An update replaces the files of a running window. Loading them into it fails or loses a draft.
    Component.onCompleted: Quickshell.watchFiles = false

    App {
        id: app
        parent: window.contentItem
        anchors.fill: parent
        quits: true
        shown: window.visible
        dismissHint: "Close calendar (Esc)"
        onRequest: message => helper.write(JSON.stringify(message) + "\n")
        onDismiss: Qt.quit()
    }

    Process {
        id: helper
        command: ["python3", "-u", Quickshell.shellDir + "/helper.py"]
        stdinEnabled: true
        running: true
        stdout: SplitParser {
            onRead: data => app.receive(JSON.parse(data))
        }
        onStarted: app.connected()
        // Also reached when python3 cannot be started, unlike onExited.
        onRunningChanged: if (!running) {
            app.disconnected()
            restart.start()
        }
    }
    Timer {
        id: restart
        interval: 3000
        onTriggered: helper.running = true
    }
    onClosed: Qt.quit()
}
