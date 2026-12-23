pragma ComponentBehavior: Bound
import QtQuick
import "layout.js" as Layout
import "words.js" as Words

// Six weeks. The owner sets `cursor` when `dayPicked` arrives.
FocusScope {
    id: month
    readonly property Theme theme: Theme {}
    property var events: []
    property var copies: ({}) // by the key of an event, the same event in other calendars
    property string firstDay
    property string cursor
    property string today
    readonly property var days: Layout.days(firstDay, 42)
    readonly property real rowHeight: (height - names.height) / 6
    readonly property real columnWidth: width / 7
    readonly property int numberLine: 21
    readonly property int step: theme.row + 1
    readonly property int lanes: Math.max(1, Math.min(3, Math.floor((rowHeight - numberLine) / step)))
    property string focusedKey: ""
    readonly property var focusedEvent: activeFocus && focusedKey ? events.find(event => event.key === focusedKey) ?? null : null
    signal dayPicked(string day)
    signal dayOpened(string day)
    signal eventOpened(var event)

    // New events replace the blocks, so the focused one is found again by its key.
    onEventsChanged: Qt.callLater(month.restoreFocus)
    function restoreFocus() {
        if (activeFocus && focusedKey && !focusEvent(focusedKey)) grid.forceActiveFocus()
    }
    function focusDay() {
        grid.forceActiveFocus()
    }
    function focusEvent(key) {
        for (let row = 0; row < weeks.count; row++) {
            const block = (weeks.itemAt(row) as Week)?.block(key)
            if (block) {
                block.forceActiveFocus(Qt.TabFocusReason)
                return true
            }
        }
        return false
    }

    Keys.onReturnPressed: dayOpened(cursor)
    Keys.onEnterPressed: dayOpened(cursor)

    Row {
        id: names
        height: month.theme.strip
        Repeater {
            model: Layout.days(month.firstDay, 7)
            LabelText {
                required property string modelData
                width: month.columnWidth
                height: names.height
                leftPadding: month.theme.unit
                text: Words.dateText(modelData, "ddd")
                font.pixelSize: month.theme.small
                color: month.theme.muted
            }
        }
    }

    component Week: Item {
        id: week
        required property int index
        readonly property var days: month.days.slice(index * 7, index * 7 + 7)
        readonly property var bars: Layout.spanBars(month.events, days)
        width: month.width
        height: month.rowHeight
        y: index * month.rowHeight

        function block(key) {
            for (let index = 0; index < blocks.count; index++) {
                const item = blocks.itemAt(index) as EventBlock
                if (item?.visible && item.event.key === key) return item
            }
            return null
        }

        Rectangle { width: parent.width; height: 1; color: month.theme.grid }
        Repeater {
            model: week.days
            Rectangle {
                id: cell
                required property string modelData
                required property int index
                readonly property bool picked: modelData === month.cursor
                readonly property bool isToday: modelData === month.today
                readonly property int hidden: week.bars.filter(bar => bar.lane >= month.lanes && bar.from <= index && bar.to >= index).length
                objectName: "day-" + modelData
                x: index * month.columnWidth
                width: month.columnWidth
                height: week.height
                radius: month.theme.unit
                color: picked ? month.theme.selection : dayMouse.containsMouse ? month.theme.hover : "transparent"
                border.color: picked ? (grid.activeFocus ? month.theme.primary : month.theme.line) : "transparent"
                MouseArea {
                    id: dayMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    onClicked: {
                        grid.forceActiveFocus()
                        month.dayPicked(cell.modelData)
                    }
                    onDoubleClicked: month.dayOpened(cell.modelData)
                }
                Rectangle {
                    x: 2
                    y: 2
                    width: number.implicitWidth + 10
                    height: 18
                    radius: height / 2
                    color: cell.isToday ? month.theme.primary : "transparent"
                    LabelText {
                        id: number
                        anchors.centerIn: parent
                        text: Number(cell.modelData.slice(8))
                        font.pixelSize: month.theme.small
                        font.bold: cell.isToday
                        color: cell.isToday ? month.theme.surface
                            : cell.modelData.slice(0, 7) === month.days[10].slice(0, 7) ? month.theme.ink : month.theme.disabled
                    }
                }
                ActionButton {
                    objectName: "more-" + cell.modelData
                    visible: cell.hidden > 0
                    anchors.right: parent.right
                    anchors.rightMargin: 2
                    y: 2
                    implicitHeight: 18
                    implicitWidth: contentItem.implicitWidth + 10
                    text: "+" + cell.hidden
                    hint: "Open " + Words.longDate(cell.modelData) + ", " + Words.count(cell.hidden, "more event", "more events")
                    focusPolicy: cell.picked ? Qt.TabFocus : Qt.NoFocus
                    onClicked: month.dayOpened(cell.modelData)
                }
            }
        }
        Repeater {
            id: blocks
            model: week.bars
            EventBlock {
                required property var modelData
                event: modelData.event
                copies: month.copies[event.key] ?? []
                first: modelData.first
                last: modelData.last
                visible: modelData.lane < month.lanes
                x: modelData.from * month.columnWidth + 2
                y: month.numberLine + modelData.lane * month.step
                width: (modelData.to - modelData.from + 1) * month.columnWidth - 4
                height: month.theme.row
                // Tab reaches the events of the picked day only; arrows change the day.
                focusPolicy: week.days[modelData.from] <= month.cursor && month.cursor <= week.days[modelData.to] ? Qt.TabFocus : Qt.NoFocus
                onActiveFocusChanged: if (activeFocus) month.focusedKey = event.key
                onClicked: month.eventOpened(event)
            }
        }
    }

    Item {
        id: grid
        anchors.top: names.bottom
        width: parent.width
        height: month.rowHeight * 6
        focus: true
        activeFocusOnTab: true
        onActiveFocusChanged: if (activeFocus) month.focusedKey = ""
        Accessible.role: Accessible.Table
        Accessible.focusable: true
        Accessible.name: Words.longDate(month.cursor) + ", "
            + Words.count(Layout.daySegments(month.events, [month.cursor])[0].length, "event", "events")
        Repeater {
            id: weeks
            model: 6
            Week {}
        }
    }
}
