.pragma library

// Dates are "YYYY-MM-DD" strings and times are "HH:MM", as in docs/protocol.md.
// UTC is used only to count days, so clock changes cannot shift a date.

const DAY = 86400000
const FULL_DAY = 1440
const SHORTEST = 30 // minutes a block needs to stay readable

function addDays(day, count) {
    return new Date(Date.parse(day + "T00:00:00Z") + count * DAY).toISOString().slice(0, 10)
}

// `count` days from `first`.
function days(first, count) {
    return Array.from({length: count}, (_, index) => addDays(first, index))
}

// The first day of the week that holds `day`. `firstWeekday` is "monday" or "sunday".
function weekStart(day, firstWeekday) {
    const weekday = new Date(day + "T00:00:00Z").getUTCDay()
    return addDays(day, -(firstWeekday === "sunday" ? weekday : (weekday + 6) % 7))
}

// The 42 days shown for the month that holds `day`.
function monthGrid(day, firstWeekday) {
    const month = day.slice(0, 7)
    return days(weekStart(month + "-01", firstWeekday), 42).map(each => ({date: each, inMonth: each.slice(0, 7) === month}))
}

function minutes(time) {
    return Number(time.slice(0, 2)) * 60 + Number(time.slice(3))
}

// The last day an event is drawn on. An event ending at midnight does not touch the next day.
function lastDay(event) {
    if (event.all_day || event.end_time !== "00:00" || event.end_date <= event.start_date) return event.end_date
    return addDays(event.end_date, -1)
}

// For each of `shown` (consecutive days), the parts of the events on that day, in the order of `events`:
// {event, first, last, start, end}. `first` and `last` tell whether the event begins or ends there;
// `start` and `end` are minutes of the day.
function daySegments(events, shown) {
    const result = shown.map(() => [])
    for (const event of events) {
        const last = lastDay(event)
        shown.forEach((day, index) => {
            if (day < event.start_date || day > last) return
            const segment = {event: event, first: day === event.start_date, last: day === last, start: 0, end: FULL_DAY}
            if (!event.all_day) {
                if (segment.first) segment.start = minutes(event.start_time)
                if (day === event.end_date) segment.end = minutes(event.end_time)
                // When clocks go back, an event can end at an earlier wall time than it began.
                segment.end = Math.max(segment.start, segment.end)
            }
            result[index].push(segment)
        })
    }
    return result
}

// Place the timed segments of one day side by side: each gets `column` and `columns`, the number of
// columns in its group of overlapping segments.
function overlapColumns(segments) {
    const placed = segments.filter(segment => !segment.event.all_day).map(segment => {
        const start = Math.min(segment.start, FULL_DAY - SHORTEST)
        return Object.assign({}, segment, {start: start, end: Math.max(segment.end, start + SHORTEST)})
    })
    placed.sort((a, b) => a.start - b.start || b.end - a.end)
    let group = []
    let ends = []
    const close = () => {
        for (const segment of group) segment.columns = ends.length
        group = []
        ends = []
    }
    for (const segment of placed) {
        if (group.length && segment.start >= Math.max(...ends)) close()
        const free = ends.findIndex(end => end <= segment.start)
        segment.column = free < 0 ? ends.length : free
        ends[segment.column] = segment.end
        group.push(segment)
    }
    close()
    return placed
}
