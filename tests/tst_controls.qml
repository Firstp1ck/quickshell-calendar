import QtQuick
import QtTest
import "../quickshell/calendar"

Item {
    width: 500
    height: 300
    Theme { id: theme }
    ActionButton { id: button; x: 10; y: 10; text: "Save" }
    ActionButton { id: icon; x: 200; y: 10; text: "\uf00d"; symbol: true; hint: "Close" }
    Entry { id: entry; x: 10; y: 60; width: 200 }
    LabelText { id: label; x: 10; y: 100; width: 60; text: "<b>Lunch</b> with everybody" }
    Choice {
        id: choice
        x: 10
        y: 150
        options: [{value: "day", text: "Day"}, {value: "week", text: "Week"}, {value: "month", text: "Month"}]
        value: "week"
        onChosen: value => { checks.chosen.push(value); choice.value = value }
    }

    Choice {
        id: answer
        x: 10
        y: 200
        options: [{value: true, text: "Yes"}, {value: false, text: "No"}]
        value: false
        onChosen: value => checks.chosen.push(value)
    }

    TestCase {
        id: checks
        name: "Controls"
        when: windowShown
        property var chosen: []
        SignalSpy { id: clicks; target: button; signalName: "clicked" }

        function init() {
            choice.value = "week"
            chosen = []
            clicks.clear()
            button.enabled = true
            button.selected = false
            mouseMove(checks.parent, 490, 290)
        }
        function part(index, owner = choice) {
            return Array.from(owner.children).filter(each => each.text !== undefined)[index]
        }

        function test_theme_values() {
            const colors = {surface: "#11111b", primary: "#96d8ff", ink: "#cdd6f4", muted: "#a6adc8", warning: "#f9e2af",
                            hover: "#122646", error: "#ff7b92"}
            for (const name in colors) verify(Qt.colorEqual(theme[name], colors[name]), name)
            compare([theme.radius, theme.unit, theme.body, theme.inset, theme.face], [10, 6, 14, 16, "JetBrainsMono Nerd Font"])
        }
        function test_button_states() {
            verify(Qt.colorEqual((button.contentItem as Text).color, theme.ink))
            button.selected = true
            verify(Qt.colorEqual((button.contentItem as Text).color, theme.primary))
            mouseMove(button, 5, 5)
            tryVerify(() => Qt.colorEqual((button.background as Rectangle).color, theme.hover))
            mouseClick(button)
            compare(clicks.count, 1)
            button.enabled = false
            mouseClick(button)
            compare(clicks.count, 1)
            compare(icon.Accessible.name, "Close")
        }
        function test_entry_marks_focus_and_errors() {
            verify(Qt.colorEqual((entry.background as Rectangle).border.color, theme.line))
            entry.forceActiveFocus()
            verify(Qt.colorEqual((entry.background as Rectangle).border.color, theme.primary))
            entry.invalid = true
            verify(Qt.colorEqual((entry.background as Rectangle).border.color, theme.error))
            entry.invalid = false
        }
        function test_remote_text_stays_plain() {
            compare(label.textFormat, Text.PlainText)
            verify(label.truncated)
        }
        function test_choice_by_mouse() {
            verify(part(1).selected && !part(0).selected && !part(2).selected)
            mouseClick(part(2))
            compare(chosen, ["month"])
            verify(part(2).selected && !part(1).selected)
            mouseClick(part(2))
            compare(chosen, ["month"])
        }
        function test_choice_by_keyboard() {
            part(1).forceActiveFocus(Qt.TabFocusReason)
            keyClick(Qt.Key_Left)
            compare(chosen, ["day"])
            verify(part(0).activeFocus)
            keyClick(Qt.Key_Left)
            compare(chosen, ["day"])
            keyClick(Qt.Key_Right)
            keyClick(Qt.Key_Right)
            compare(chosen, ["day", "week", "month"])
        }
        function test_choice_with_yes_and_no() {
            verify(part(1, answer).selected)
            mouseClick(part(0, answer))
            compare(chosen, [true])
        }
    }
}
