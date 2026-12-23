pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import "words.js" as Words

// One event in a view: a bar in the account color, a faint tint, and a symbol while an edit is open.
AbstractButton {
    id: block
    readonly property Theme theme: Theme {}
    property var event
    property var copies: [] // the same event in other calendars
    property bool first: true // the event begins in this block
    property bool last: true // the event ends in this block
    property bool tall: false // the title may wrap and the time gets its own line
    readonly property bool deleting: event.edit?.operation === "delete"
    readonly property bool roomy: width >= theme.narrow
    readonly property var colors: [...new Set([event, ...copies].map(each => each.color))]
    // The colors stand side by side, or above each other where that would take the room of the title.
    readonly property bool beside: width >= theme.narrow + theme.bar * (colors.length - 1)
    readonly property int edge: beside ? theme.bar * colors.length : theme.bar
    readonly property string time: event.all_day || !first ? "" : event.start_time
    readonly property int lines: tall ? Math.max(1, Math.floor((height - 4) / (theme.small + 4))) : 1
    padding: 0
    hoverEnabled: true
    text: Words.title(event)
    Accessible.name: [Words.spoken(event), Words.copiesText(copies)].filter(Boolean).join(", ")
    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }

    background: Rectangle {
        // An opaque base keeps grid lines out of the text.
        color: block.theme.surface
        radius: block.theme.bar
        Rectangle {
            anchors.fill: parent
            radius: parent.radius
            topLeftRadius: block.first ? radius : 0
            bottomLeftRadius: topLeftRadius
            topRightRadius: block.last ? radius : 0
            bottomRightRadius: topRightRadius
            color: block.theme.tint(block.event.color)
            border.color: block.activeFocus ? block.theme.primary : block.hovered ? block.theme.line : "transparent"
        }
        Repeater {
            model: block.colors
            Rectangle {
                required property string modelData
                required property int index
                objectName: "color"
                x: block.beside ? index * width : 0
                y: block.beside ? 0 : index * height
                width: block.theme.bar
                height: block.height / (block.beside ? 1 : block.colors.length)
                color: modelData
            }
        }
    }
    Loader {
        active: block.hovered
        sourceComponent: ToolTip {
            id: tip
            parent: block
            visible: true
            delay: 500
            width: Math.min(implicitWidth, 360)
            text: [block.text, Words.eventTime(block.event), Words.copiesText(block.copies)].filter(Boolean).join("\n")
            // The default one would show remote text as rich text.
            contentItem: LabelText {
                objectName: "tip"
                text: tip.text
                font.pixelSize: block.theme.small
                wrapMode: Text.Wrap
            }
            background: Rectangle {
                radius: block.theme.unit
                color: block.theme.surface
                border.color: block.theme.line
            }
        }
    }
    contentItem: Item {
        clip: !block.roomy
        LabelText {
            id: mark
            objectName: "mark"
            // The title, or at least its ellipsis, comes first.
            readonly property bool fits: x + implicitWidth + gap + ellipsis.advanceWidth + 2 <= block.width
            readonly property int gap: block.roomy ? 4 : 1
            visible: !!block.event.edit && fits
            x: block.edge + (block.roomy ? 4 : 1)
            y: 2
            height: block.theme.small + 3
            text: Words.EDITS[block.event.edit?.state]?.symbol ?? ""
            // A symbol is about as wide as its size, so a narrow block gets a smaller one.
            font.pixelSize: Math.max(1, Math.min(block.theme.small, Math.floor(block.width - x - 1)))
            elide: Text.ElideNone
            color: block.event.edit?.state === "failed" ? block.theme.error
                : block.event.edit?.state === "conflict" ? block.theme.warning : block.theme.ink
        }
        LabelText {
            id: label
            objectName: "label"
            readonly property bool wraps: block.tall && block.lines > 1 && width >= block.theme.inset
            readonly property bool twoLines: block.tall && block.lines > 1 && block.roomy
            x: mark.visible ? mark.x + mark.width + mark.gap : block.edge + (block.roomy ? 4 : 2)
            y: block.tall ? 2 : 0
            width: Math.max(0, parent.width - x - 2)
            height: block.tall ? Math.min(implicitHeight, parent.height - 4) : parent.height
            visible: width >= ellipsis.advanceWidth
            text: block.time && block.roomy && !twoLines ? block.time + " " + block.text : block.text
            font.pixelSize: block.theme.tiny
            font.strikeout: block.deleting
            color: block.deleting ? block.theme.muted : block.theme.ink
            wrapMode: wraps ? Text.Wrap : Text.NoWrap
            maximumLineCount: block.roomy ? Math.max(1, block.lines - (twoLines ? 1 : 0)) : Math.min(3, block.lines)
        }
        Rectangle {
            objectName: "dot"
            visible: !!block.event.edit && !mark.fits
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: 1
            width: 5
            height: width
            radius: width / 2
            color: mark.color
        }
        TextMetrics {
            id: ellipsis
            font: label.font
            text: "…"
        }
        LabelText {
            visible: label.twoLines
            x: label.x
            y: label.y + label.height
            width: label.width
            text: block.time ? block.time + (block.width < block.theme.wide ? "" : " – " + block.event.end_time) : "until " + block.event.end_time
            font.pixelSize: block.theme.tiny
            color: block.theme.muted
        }
    }
}
