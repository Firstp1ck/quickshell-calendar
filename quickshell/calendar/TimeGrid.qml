pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import "layout.js" as Layout
import "words.js" as Words

// One day or one week: an all-day row over 24 hours. The owner sets `cursor` when `dayPicked` arrives.
FocusScope {
    id: view
    readonly property Theme theme: Theme {}
    property var events: []
    property var copies: ({}) // by the key of an event, the same event in other calendars
    property string firstDay
    property int dayCount: 7
    property string cursor
    property string today
    property int minute: 0 // of the current day
    property bool complete: true // false while events may be missing
    readonly property var days: Layout.days(firstDay, dayCount)
    readonly property real columnWidth: (width - theme.gutter - theme.unit) / dayCount
    readonly property var segments: Layout.daySegments(events, days)
    readonly property var allDay: Layout.spanBars(events.filter(event => event.all_day), days)
    readonly property bool empty: segments.every(day => !day.length)
    property string focusedKey: ""
    readonly property var focusedEvent: activeFocus && focusedKey ? events.find(event => event.key === focusedKey) ?? null : null
    signal dayPicked(string day)
    signal dayOpened(string day)
    signal slotPicked(string day, string time) // an empty place; `time` is empty in the all-day row
    signal eventOpened(var event)

    onEventsChanged: Qt.callLater(view.restoreFocus)
    function restoreFocus() {
        if (activeFocus && focusedKey && !focusEvent(focusedKey)) hours.forceActiveFocus()
    }
    // The blocks of the picked day in reading order.
    function dayBlocks() {
        const picked = days.indexOf(cursor)
        const blocks = []
        allDay.forEach((bar, index) => {
            if (bar.from <= picked && picked <= bar.to) blocks.push(bars.itemAt(index))
        })
        const column = columns.itemAt(picked) as DayColumn
        return blocks.concat(column ? column.blocks() : [])
    }
    function focusBlock(block) {
        block.forceActiveFocus(Qt.TabFocusReason)
    }
    function focusDay() {
        hours.forceActiveFocus()
    }
    function focusEvent(key) {
        const block = dayBlocks().find(each => each.event.key === key)
        if (block) focusBlock(block)
        return !!block
    }
    // Focus the next or previous event of the picked day.
    function stepEvent(by) {
        const blocks = dayBlocks()
        if (!blocks.length) return scrollTo(hours.contentY + by * theme.hour)
        const now = focusedKey ? blocks.findIndex(each => each.event.key === focusedKey) : -1
        focusBlock(blocks[now < 0 ? (by > 0 ? 0 : blocks.length - 1) : Math.max(0, Math.min(blocks.length - 1, now + by))])
    }
    function scrollTo(y) {
        hours.contentY = Math.max(0, Math.min(hours.contentHeight - hours.height, y))
    }
    function reveal(flickable, block) {
        const lowest = block.y + Math.min(block.height, flickable.height) - flickable.height
        flickable.contentY = Math.max(0, lowest, Math.min(flickable.contentY, block.y))
    }
    function nowShown() {
        return nowLine.day >= 0 && nowLine.y >= hours.contentY && nowLine.y <= hours.contentY + hours.height
    }
    // Start near 07:00, moved as far as needed to show the current time. The owner calls this when the view opens.
    function showWorkday() {
        const now = days.includes(today) ? minute : 480
        const shown = hours.height / theme.hour * 60
        scrollTo(Math.max(now + 90 - shown, Math.min(420, now - 60)) / 60 * theme.hour - theme.unit)
    }

    Keys.onReturnPressed: if (dayCount > 1) dayOpened(cursor)
    Keys.onEnterPressed: if (dayCount > 1) dayOpened(cursor)

    Row {
        id: names
        x: view.theme.gutter
        height: view.theme.strip
        Repeater {
            model: view.days
            Item {
                id: name
                required property string modelData
                readonly property bool isToday: modelData === view.today
                objectName: "name-" + modelData
                width: view.columnWidth
                height: names.height
                Rectangle {
                    anchors.centerIn: parent
                    width: Math.min(parent.width - 4, nameText.implicitWidth + 16)
                    height: 22
                    radius: height / 2
                    color: name.isToday ? view.theme.primary : nameMouse.containsMouse && view.dayCount > 1 ? view.theme.hover
                        : name.modelData === view.cursor ? view.theme.selection : "transparent"
                    border.color: name.modelData === view.cursor && hours.activeFocus ? view.theme.ink : "transparent"
                    LabelText {
                        id: nameText
                        anchors.centerIn: parent
                        width: Math.min(implicitWidth, name.width - 8)
                        text: Words.dateText(name.modelData, view.dayCount > 1 ? "ddd d" : "dddd")
                        font.pixelSize: view.theme.button
                        font.bold: name.isToday
                        color: name.isToday ? view.theme.surface : view.theme.ink
                    }
                }
                MouseArea {
                    id: nameMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    onClicked: if (view.dayCount > 1) view.dayOpened(name.modelData)
                }
            }
        }
    }

    LabelText {
        y: names.height
        width: view.theme.gutter - view.theme.unit
        height: view.theme.row
        horizontalAlignment: Text.AlignRight
        text: "all day"
        font.pixelSize: view.theme.tiny
        color: view.theme.muted
    }
    Flickable {
        id: allDayRow
        readonly property int step: view.theme.row + 1
        readonly property int lanes: Math.max(1, ...view.allDay.map(bar => bar.lane + 1))
        x: view.theme.gutter
        y: names.height
        width: view.width - x
        // Half a row more shows that the rest can be scrolled to.
        height: Math.min(lanes, 3.5) * step
        contentHeight: lanes * step
        interactive: contentHeight > height
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
        MouseArea {
            objectName: "all-day-row"
            width: view.columnWidth * view.dayCount
            height: allDayRow.contentHeight
            onClicked: mouse => {
                const day = view.days[Math.floor(mouse.x / view.columnWidth)]
                hours.forceActiveFocus()
                view.dayPicked(day)
                view.slotPicked(day, "")
            }
        }
        LabelText {
            objectName: "empty"
            visible: view.empty && view.complete
            width: view.columnWidth * view.dayCount
            height: view.theme.row
            horizontalAlignment: Text.AlignHCenter
            text: view.dayCount > 1 ? "No events this week" : "No events on this day"
            font.pixelSize: view.theme.small
            color: view.theme.muted
        }
        Repeater {
            id: bars
            model: view.allDay
            EventBlock {
                required property var modelData
                event: modelData.event
                copies: view.copies[event.key] ?? []
                first: modelData.first
                last: modelData.last
                x: modelData.from * view.columnWidth + 2
                y: modelData.lane * allDayRow.step
                width: (modelData.to - modelData.from + 1) * view.columnWidth - 4
                height: view.theme.row
                focusPolicy: view.days[modelData.from] <= view.cursor && view.cursor <= view.days[modelData.to] ? Qt.TabFocus : Qt.NoFocus
                onActiveFocusChanged: {
                    if (!activeFocus) return
                    view.focusedKey = event.key
                    view.reveal(allDayRow, this)
                }
                onClicked: view.eventOpened(event)
            }
        }
    }
    Rectangle {
        anchors.bottom: hours.top
        width: parent.width
        height: 1
        color: view.theme.line
    }

    component DayColumn: Item {
        id: column
        required property string modelData
        required property int index
        readonly property var placed: Layout.overlapColumns(view.segments[index] ?? [])
        x: view.theme.gutter + index * view.columnWidth
        width: view.columnWidth
        height: hours.contentHeight

        function blocks() {
            return Array.from({length: timed.count}, (_, index) => timed.itemAt(index))
        }

        Rectangle {
            anchors.fill: parent
            visible: view.dayCount > 1 && column.modelData === view.today
            color: view.theme.selection
            opacity: 0.5
        }
        Rectangle { width: 1; height: parent.height; color: view.theme.grid }
        MouseArea {
            anchors.fill: parent
            onClicked: mouse => {
                hours.forceActiveFocus()
                view.dayPicked(column.modelData)
                const half = Math.floor(mouse.y / view.theme.hour * 2)
                view.slotPicked(column.modelData, String(Math.floor(half / 2)).padStart(2, "0") + (half % 2 ? ":30" : ":00"))
            }
        }
        Repeater {
            id: timed
            model: column.placed
            EventBlock {
                required property var modelData
                readonly property real share: (column.width - 4) / modelData.columns
                event: modelData.event
                copies: view.copies[event.key] ?? []
                first: modelData.first
                last: modelData.last
                tall: true
                x: 2 + modelData.column * share
                y: modelData.start / 60 * view.theme.hour
                width: share - 2
                height: (modelData.end - modelData.start) / 60 * view.theme.hour - 1
                // The column goes first when the days change.
                focusPolicy: column?.modelData === view.cursor ? Qt.TabFocus : Qt.NoFocus
                onActiveFocusChanged: {
                    if (!activeFocus) return
                    view.focusedKey = event.key
                    view.reveal(hours, this)
                }
                onClicked: view.eventOpened(event)
            }
        }
    }

    Flickable {
        id: hours
        objectName: "hours"
        anchors.top: allDayRow.bottom
        anchors.topMargin: 3
        anchors.bottom: parent.bottom
        width: parent.width
        contentHeight: 24 * view.theme.hour
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        focus: true
        activeFocusOnTab: true
        onActiveFocusChanged: if (activeFocus) view.focusedKey = ""
        Accessible.role: Accessible.Table
        Accessible.focusable: true
        Accessible.name: Words.longDate(view.cursor) + ", "
            + Words.count((view.segments[view.days.indexOf(view.cursor)] ?? []).length, "event", "events")
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Repeater {
            model: 23
            Item {
                required property int index
                y: (index + 1) * view.theme.hour
                width: view.width
                LabelText {
                    y: -height / 2
                    width: view.theme.gutter - view.theme.unit
                    horizontalAlignment: Text.AlignRight
                    // The current time takes the place of an hour it would cover.
                    visible: !nowLine.visible || Math.abs((parent.index + 1) * 60 - view.minute) > 15
                    text: String(parent.index + 1).padStart(2, "0") + ":00"
                    font.pixelSize: view.theme.tiny
                    color: view.theme.muted
                }
                Rectangle {
                    x: view.theme.gutter
                    width: parent.width - x
                    height: 1
                    color: view.theme.grid
                }
            }
        }
        Rectangle {
            visible: nowLine.visible
            x: view.theme.gutter + nowLine.day * view.columnWidth
            y: nowLine.y - 1
            width: view.columnWidth
            height: 3
            color: view.theme.primary
        }
        Repeater {
            id: columns
            model: view.days
            DayColumn {}
        }
        Item {
            id: nowLine
            objectName: "now"
            readonly property int day: view.days.indexOf(view.today)
            visible: day >= 0
            y: view.minute / 60 * view.theme.hour
            LabelText {
                objectName: "nowLabel"
                // Around midnight it stays inside the grid.
                y: Math.max(0, Math.min(hours.contentHeight - height, nowLine.y - height / 2)) - nowLine.y
                width: view.theme.gutter - view.theme.unit
                horizontalAlignment: Text.AlignRight
                text: String(Math.floor(view.minute / 60)).padStart(2, "0") + ":" + String(view.minute % 60).padStart(2, "0")
                font.pixelSize: view.theme.tiny
                font.bold: true
                color: view.theme.primary
            }
            // Thin over the events, so their text stays readable.
            Rectangle {
                x: view.theme.gutter + nowLine.day * view.columnWidth
                width: view.columnWidth
                height: 1
                color: view.theme.primary
            }
            Rectangle {
                x: view.theme.gutter + nowLine.day * view.columnWidth - 3
                y: -4
                width: 8
                height: 8
                radius: 4
                color: view.theme.primary
            }
        }
    }
}
