import QtQuick
import QtTest
import "../quickshell/calendar/layout.js" as Layout

TestCase {
    name: "Layout"

    function timed(title, start, end, startDate, endDate) {
        return {title: title, all_day: false, start_date: startDate ?? "2026-03-10", start_time: start,
                end_date: endDate ?? startDate ?? "2026-03-10", end_time: end}
    }
    function allDay(title, first, last) {
        return {title: title, all_day: true, start_date: first, start_time: null, end_date: last, end_time: null}
    }

    function test_month_grid_data() {
        return [
            {tag: "monday", day: "2026-03-17", weekday: "monday", first: "2026-02-23", last: "2026-04-05"},
            {tag: "sunday", day: "2026-03-17", weekday: "sunday", first: "2026-03-01", last: "2026-04-11"},
            {tag: "month starting on monday", day: "2026-06-30", weekday: "monday", first: "2026-06-01", last: "2026-07-12"},
            {tag: "over new year", day: "2026-12-31", weekday: "monday", first: "2026-11-30", last: "2027-01-10"},
            {tag: "clocks go back", day: "2026-10-01", weekday: "monday", first: "2026-09-28", last: "2026-11-08"}
        ]
    }
    function test_month_grid(data) {
        const grid = Layout.monthGrid(data.day, data.weekday)
        compare(grid.length, 42)
        compare(new Set(grid.map(each => each.date)).size, 42)
        compare(grid[0].date, data.first)
        compare(grid[41].date, data.last)
        verify(grid.every(each => each.inMonth === (each.date.slice(0, 7) === data.day.slice(0, 7))))
    }
    function test_week() {
        compare(Layout.weekStart("2026-03-29", "monday"), "2026-03-23")
        compare(Layout.weekStart("2026-03-29", "sunday"), "2026-03-29")
        compare(Layout.days("2026-03-28", 3), ["2026-03-28", "2026-03-29", "2026-03-30"])
    }

    function test_add_months() {
        compare(Layout.addMonths("2026-03-31", -1), "2026-02-28")
        compare(Layout.addMonths("2026-12-10", 1), "2027-01-10")
        compare(Layout.addMonths("2026-01-10", -1), "2025-12-10")
        compare(Layout.addMonths("2028-01-31", 1), "2028-02-29")
    }

    function bars(events) {
        return Layout.spanBars(events, Layout.days("2026-03-09", 7)).map(bar => [bar.event.title, bar.from, bar.to, bar.lane, bar.first, bar.last])
    }
    function test_span_bars() {
        compare(bars([allDay("before", "2026-03-01", "2026-03-08"), allDay("over", "2026-03-06", "2026-03-10"),
                      timed("one", "09:00", "10:00"), allDay("on", "2026-03-15", "2026-03-20"),
                      timed("free lane", "09:00", "10:00", "2026-03-11"), allDay("after", "2026-03-16", "2026-03-16")]),
                [["over", 0, 1, 0, false, true], ["one", 1, 1, 1, true, true], ["on", 6, 6, 0, true, false],
                 ["free lane", 2, 2, 0, true, true]])
    }

    function parts(event) {
        return Layout.daySegments([event], Layout.days("2026-03-09", 4))
            .map(day => day.map(each => [each.start, each.end, each.first, each.last])[0] ?? null)
    }
    function test_day_segments() {
        compare(parts(timed("a", "09:30", "10:00")), [null, [570, 600, true, true], null, null])
        compare(parts(timed("over midnight", "22:00", "02:00", "2026-03-10", "2026-03-11")),
                [null, [1320, 1440, true, false], [0, 120, false, true], null])
        compare(parts(timed("until midnight", "22:00", "00:00", "2026-03-10", "2026-03-11")),
                [null, [1320, 1440, true, true], null, null])
        compare(parts(timed("no length at midnight", "00:00", "00:00")), [null, [0, 0, true, true], null, null])
        compare(parts(allDay("trip", "2026-03-01", "2026-03-10")), [[0, 1440, false, false], [0, 1440, false, true], null, null])
        compare(parts(timed("clocks go back", "02:45", "02:15")), [null, [165, 165, true, true], null, null])
    }

    function columns(events) {
        const day = Layout.daySegments(events, ["2026-03-10"])[0]
        return Layout.overlapColumns(day).map(each => [each.event.title, each.column, each.columns])
    }
    function test_overlap_columns() {
        compare(columns([timed("a", "09:00", "10:30"), timed("b", "10:00", "11:00"), timed("c", "10:15", "10:45"),
                         timed("d", "10:45", "12:00"), timed("later", "12:00", "13:00"), allDay("trip", "2026-03-10", "2026-03-10")]),
                [["a", 0, 3], ["b", 1, 3], ["c", 2, 3], ["d", 0, 3], ["later", 0, 1]])
        compare(columns([timed("long", "08:00", "18:00"), timed("one", "09:00", "10:00"), timed("two", "10:00", "11:00")]),
                [["long", 0, 2], ["one", 1, 2], ["two", 1, 2]])
    }
    function test_short_events_do_not_cover_each_other() {
        compare(columns([timed("a", "09:00", "09:05"), timed("b", "09:10", "09:15")]), [["a", 0, 2], ["b", 1, 2]])
        const late = Layout.overlapColumns(Layout.daySegments([timed("late", "23:55", "23:59")], ["2026-03-10"])[0])[0]
        compare([late.start, late.end], [1410, 1440])
    }
}
