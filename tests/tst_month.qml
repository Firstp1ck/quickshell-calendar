import QtQuick
import QtTest
import "../quickshell/calendar"
import "../quickshell/calendar/layout.js" as Layout

Item {
    id: stage
    width: 860
    height: 640
    MonthView {
        id: month
        anchors.fill: parent
        firstDay: "2026-02-23"
        cursor: "2026-03-10"
        today: "2026-03-10"
        onDayPicked: day => { month.cursor = day; checks.picked.push(day) }
        onDayOpened: day => checks.opened.push(day)
        onEventOpened: event => checks.events.push(event.title)
    }

    TestCase {
        id: checks
        name: "Month"
        when: windowShown
        property var fixture: null
        property var picked: []
        property var opened: []
        property var events: []

        function initTestCase() {
            const request = new XMLHttpRequest()
            request.open("GET", Qt.resolvedUrl("fixtures/protocol/range.json"), false)
            request.send()
            verify(request.responseText, "Set QML_XHR_ALLOW_FILE_READ=1")
            fixture = JSON.parse(request.responseText).reply.events
        }
        function init() {
            picked = []
            opened = []
            events = []
            stage.width = 860
            stage.height = 640
            month.firstDay = "2026-02-23"
            month.cursor = "2026-03-10"
            month.events = fixture
            month.focusDay()
        }
        function blocks(title, item = month) {
            const own = item instanceof EventBlock && item.visible && item.text === title ? [item] : []
            return Array.from(item.children).reduce((found, child) => found.concat(blocks(title, child)), own)
        }
        function place(block) { return block.mapToItem(month, 0, 0).x }
        function allDay(title, first, last) {
            return Object.assign({}, fixture[0], {key: title, title: title, start_date: first, end_date: last})
        }

        function test_span_over_a_week_border() {
            const [first, second] = blocks("Ski week")
            compare(blocks("Ski week").length, 2)
            fuzzyCompare(place(first), 4 * month.columnWidth, 3)
            fuzzyCompare(first.width, 3 * month.columnWidth, 5)
            verify(first.first && !first.last)
            compare(Math.round(place(second)), 2)
            fuzzyCompare(second.width, 2 * month.columnWidth, 5)
            verify(!second.first && second.last)
        }
        function test_three_events_then_more() {
            const more = findChild(month, "more-2026-03-10")
            compare(more.text, "+2")
            verify(!findChild(month, "more-2026-03-11").visible)
            compare(["Birthday Tim", "Quarter planning", "Design review", "Interview"].map(title => blocks(title).length), [1, 1, 1, 0])
            mouseClick(more)
            compare(opened, ["2026-03-10"])
            compare(events, [])
        }
        function test_small_window_hides_no_event_silently() {
            stage.width = 648
            stage.height = 390
            compare(findChild(month, "more-2026-03-10").text, "+3")
            for (const title of ["Birthday Tim", "Quarter planning"]) {
                const block = blocks(title)[0]
                const cell = findChild(month, "day-2026-03-10")
                verify(block.mapToItem(cell, 0, block.height).y <= cell.height, title)
            }
        }
        function test_overlapping_spans_keep_their_lanes() {
            month.events = [allDay("a", "2026-03-09", "2026-03-11"), allDay("b", "2026-03-10", "2026-03-13"),
                            allDay("c", "2026-03-12", "2026-03-12")]
            const y = title => blocks(title)[0].y
            verify(y("b") > y("a"))
            compare(y("c"), y("a"))
        }
        function test_first_weekday() {
            month.firstDay = Layout.monthGrid("2026-03-10", "sunday")[0].date
            const cell = day => findChild(month, "day-" + day)
            compare(cell("2026-03-01").x, 0)
            fuzzyCompare(cell("2026-03-07").x, 6 * month.columnWidth, 1)
        }
        function test_an_event_in_several_calendars_has_all_colors() {
            const event = Object.assign(allDay("Fair", "2026-03-11", "2026-03-11"), {color: "#112233"})
            month.copies = {"Fair": [{color: "#445566"}, {color: "#112233"}, {color: "#778899"}]}
            month.events = [event]
            const block = blocks("Fair")[0]
            const bars = () => Array.from(block.background.children).filter(each => each.objectName === "color")
            compare(bars().map(each => String(each.color)), ["#112233", "#445566", "#778899"])
            compare(bars().map(each => [each.x, each.y, each.height]), [0, 3, 6].map(x => [x, 0, block.height]))
            const label = findChild(block, "label")
            verify(label.x >= 9)
            verify(block.Accessible.name.endsWith("In 4 calendars"), block.Accessible.name)
            // Too narrow for three colors side by side.
            block.width = 50
            compare(bars().map(each => [each.x, each.y]), [0, 1, 2].map(index => [0, index * block.height / 3]))
            verify(label.x < 9)
            month.copies = {}
        }
        function test_open_edits_have_a_symbol_and_words() {
            for (const [title, words] of [["Dentist", "Change waiting to be sent"], ["Budget 2027", "Change not sent"],
                                          ["Workshop with Bern", "Also changed elsewhere"], ["Return library books", "Deletion waiting to be sent"]]) {
                const block = blocks(title)[0]
                verify(block.Accessible.name.endsWith(words), block.Accessible.name)
                const symbols = Array.from(block.contentItem.children).filter(each => each.visible && /^[\ue000-\uf8ff]$/.test(each.text))
                compare(symbols.length, 1, title)
            }
        }
        function test_mouse_and_keyboard_open_an_event() {
            mouseClick(blocks("Dentist")[0])
            compare(events, ["Dentist"])
            keyClick(Qt.Key_Tab)
            const more = findChild(month, "more-2026-03-10")
            verify(more.activeFocus && more.visualFocus)
            keyClick(Qt.Key_Tab)
            verify(blocks("Birthday Tim")[0].activeFocus)
            keyClick(Qt.Key_Return)
            compare(events, ["Dentist", "Birthday Tim"])
            compare(opened, [])
        }
        function test_enter_and_click_on_a_day() {
            keyClick(Qt.Key_Return)
            compare(opened, ["2026-03-10"])
            mouseClick(findChild(month, "day-2026-03-04"))
            compare(picked, ["2026-03-04"])
        }
        function test_focus_survives_new_events() {
            verify(month.focusEvent("" + blocks("Birthday Tim")[0].event.key))
            month.events = fixture.filter(event => event.title !== "Dentist")
            tryVerify(() => blocks("Birthday Tim")[0].activeFocus)
            month.events = fixture.filter(event => event.title !== "Birthday Tim")
            tryCompare(month, "focusedKey", "")
            verify(month.activeFocus)
        }
    }
}
