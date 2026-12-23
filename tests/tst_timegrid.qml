import QtQuick
import QtTest
import "../quickshell/calendar"

Item {
    width: 860
    height: 560
    TimeGrid {
        id: grid
        anchors.fill: parent
        firstDay: "2026-03-09"
        cursor: "2026-03-10"
        today: "2026-03-10"
        minute: 620
        onDayPicked: day => grid.cursor = day
        onDayOpened: day => checks.opened.push(day)
        onEventOpened: event => checks.events.push(event.title)
    }

    TestCase {
        id: checks
        name: "TimeGrid"
        when: windowShown
        property var fixture: null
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
            opened = []
            events = []
            grid.parent.width = 860
            show("2026-03-09", 7, "2026-03-10")
            grid.today = "2026-03-10"
            grid.minute = 620
            grid.complete = true
            grid.events = fixture
            grid.focusDay()
            grid.showWorkday()
            wait(20)
        }
        function show(first, count, cursor) {
            grid.cursor = cursor
            grid.firstDay = first
            grid.dayCount = count
        }
        function blocks(title, item = grid) {
            const own = item instanceof EventBlock && item.visible && item.text === title ? [item] : []
            return Array.from(item.children).reduce((found, child) => found.concat(blocks(title, child)), own)
        }
        function area(title) {
            const block = blocks(title)[0]
            const place = block.mapToItem(findChild(grid, "hours").contentItem, 0, 0)
            return {left: place.x, right: place.x + block.width, top: place.y, bottom: place.y + block.height}
        }

        function test_overlaps_stand_side_by_side() {
            const [planning, review, interview] = ["Quarter planning", "Design review", "Interview"].map(area)
            verify(planning.right <= review.left && review.right <= interview.left)
            fuzzyCompare(planning.top, 9 * 44, 1)
            fuzzyCompare(planning.bottom, 10.5 * 44, 2)
            verify(area("School concert").right - area("School concert").left > grid.columnWidth - 10)
        }
        function test_all_day_span_over_a_week_border() {
            show("2026-02-23", 7, "2026-02-27")
            let bar = blocks("Ski week")[0]
            compare([blocks("Ski week").length, bar.first, bar.last], [1, true, false])
            fuzzyCompare(bar.width, 3 * grid.columnWidth, 5)
            show("2026-03-02", 7, "2026-03-02")
            bar = blocks("Ski week")[0]
            compare([bar.first, bar.last], [false, true])
            fuzzyCompare(bar.width, 2 * grid.columnWidth, 5)
        }
        function test_event_over_midnight_is_on_both_days() {
            show("2026-03-02", 7, "2026-03-06")
            const parts = blocks("Night train to Hamburg")
            compare(parts.length, 2)
            compare([parts[0].y, parts[1].y], [22 * 44, 0])
        }
        function test_clock_change_days() {
            show("2026-03-29", 1, "2026-03-29")
            compare(findChild(grid, "hours").contentHeight, 24 * 44)
            fuzzyCompare(area("Night run").top, 1.5 * 44, 1)
            fuzzyCompare(area("Night run").bottom, 3.5 * 44, 2)
            // The night clocks go back, an event can end at an earlier wall time.
            const back = Object.assign({}, fixture.find(event => event.title === "Night run"),
                {start_date: "2026-10-25", end_date: "2026-10-25", start_time: "02:45", end_time: "02:15"})
            grid.events = [back]
            show("2026-10-25", 1, "2026-10-25")
            fuzzyCompare(area("Night run").top, 2.75 * 44, 1)
            verify(blocks("Night run")[0].height >= 20)
        }
        function test_current_time() {
            const line = findChild(grid, "now")
            verify(line.visible)
            fuzzyCompare(line.y, 620 / 60 * 44, 0.1)
            show("2026-03-16", 7, "2026-03-16")
            verify(!line.visible)
        }
        function test_opens_where_the_current_time_is_visible_data() {
            return [{tag: "night", minute: 20}, {tag: "morning", minute: 620}, {tag: "late", minute: 1435}]
        }
        function test_opens_where_the_current_time_is_visible(data) {
            grid.minute = data.minute
            grid.showWorkday()
            const hours = findChild(grid, "hours")
            const y = data.minute / 60 * 44
            verify(hours.contentY >= 0 && hours.contentY <= y && y <= hours.contentY + hours.height)
        }
        function test_up_and_down_go_through_the_day() {
            const titles = []
            for (let index = 0; index < 6; index++) {
                grid.stepEvent(1)
                titles.push(grid.focusedEvent.title)
            }
            compare(titles, ["Birthday Tim", "Quarter planning", "Design review", "Interview", "School concert", "School concert"])
            const hours = findChild(grid, "hours")
            verify(area("School concert").bottom <= hours.contentY + hours.height + 1)
            grid.stepEvent(-1)
            compare(grid.focusedEvent.title, "Interview")
            keyClick(Qt.Key_Return)
            compare([events, opened], [["Interview"], []])
        }
        function test_enter_opens_the_day_from_the_week_only() {
            keyClick(Qt.Key_Return)
            compare(opened, ["2026-03-10"])
            show("2026-03-10", 1, "2026-03-10")
            keyClick(Qt.Key_Return)
            compare(opened, ["2026-03-10"])
        }
        function test_day_name_opens_the_day() {
            mouseClick(findChild(grid, "name-2026-03-12"))
            compare(opened, ["2026-03-12"])
        }
        function test_empty_only_when_everything_was_read() {
            const label = findChild(grid, "empty")
            verify(!label.visible)
            grid.events = []
            verify(label.visible)
            compare(label.text, "No events this week")
            grid.complete = false
            verify(!label.visible)
        }
        function test_open_edits_are_marked() {
            show("2026-03-16", 7, "2026-03-17")
            for (const title of ["Workshop with Bern", "Return library books", "Pottery course"]) {
                const symbols = Array.from(blocks(title)[0].contentItem.children).filter(each => each.visible && /^[\ue000-\uf8ff]$/.test(each.text))
                compare(symbols.length, 1, title)
            }
        }
        function crowd(count) {
            const base = fixture.find(event => event.title === "Workshop with Bern")
            grid.events = Array.from({length: count}, (_, index) => Object.assign({}, base, {key: "crowd" + index,
                title: "Crowd " + index, start_date: "2026-03-10", end_date: "2026-03-10", start_time: "10:00", end_time: "12:00",
                edit: index % 2 ? null : base.edit}))
            wait(20)
            return Array.from({length: count}, (_, index) => blocks("Crowd " + index)[0])
        }
        function test_narrow_blocks_keep_their_text_inside() {
            for (let count = 1; count < 12; count++) {
                for (const block of crowd(count)) {
                    const mark = findChild(block, "mark")
                    const label = findChild(block, "label")
                    const dot = findChild(block, "dot")
                    compare(mark.visible || dot.visible, !!block.event.edit)
                    verify(!mark.visible || !dot.visible)
                    if (dot.visible) verify(dot.x >= 0 && dot.x + dot.width <= block.width && dot.y + dot.height <= block.height, count + " dot")
                    if (mark.visible) verify(mark.x + Math.max(mark.width, mark.contentWidth) <= block.width, count + " " + mark.contentWidth)
                    if (label.visible) verify(label.x + label.width <= block.width, count + " label")
                    if (block.width >= 16) verify(label.visible && label.contentWidth > 0, count + " no label")
                }
            }
        }
        function test_edited_events_keep_their_title_in_the_smallest_window() {
            grid.parent.width = 650
            wait(20)
            for (let count = 1; count < 5; count++) {
                for (const block of crowd(count)) {
                    const label = findChild(block, "label")
                    verify(label.visible && label.contentWidth > 0 && label.contentWidth <= label.width + 1, count + " " + block.width)
                    verify(!block.event.edit || findChild(block, "mark").visible || findChild(block, "dot").visible)
                }
            }
            // The mark takes no room from the title.
            const [edited, other] = crowd(4)
            compare(findChild(edited, "label").width, findChild(other, "label").width)
        }
        function test_tooltip_is_plain_text() {
            grid.events = [Object.assign({}, fixture.find(event => event.title === "Interview"), {title: "<b>Bold</b> plan"})]
            wait(20)
            const block = blocks("<b>Bold</b> plan")[0]
            compare(findChild(block, "tip"), null)
            mouseMove(block, block.width / 2, block.height / 2)
            tryVerify(() => findChild(block, "tip")?.visible, 3000)
            const tip = findChild(block, "tip")
            compare(tip.textFormat, Text.PlainText)
            verify(tip.text.startsWith("<b>Bold</b> plan\n") && tip.text.includes(block.event.start_time))
            mouseMove(grid, 1, 1)
            tryVerify(() => !findChild(block, "tip"), 3000)
        }
        function test_focus_survives_new_events() {
            grid.stepEvent(1)
            grid.stepEvent(1)
            grid.events = fixture.filter(event => event.title !== "Dentist")
            tryVerify(() => blocks("Quarter planning")[0].activeFocus)
        }
    }
}
