.pragma library
.import "layout.js" as Layout

// Text about events. Dates follow the system locale, everything else is English.

const EDITS = {
    waiting: {symbol: "\uf017", text: "Change waiting to be sent"},
    sending: {symbol: "\uf017", text: "Change being sent"},
    held: {symbol: "\uf28b", text: "Change on hold until you send it"},
    failed: {symbol: "\uf06a", text: "Change not sent"},
    conflict: {symbol: "\uf071", text: "Also changed elsewhere"}
}

function dateText(day, format) {
    // Noon exists on every day, midnight does not in zones that change clocks then.
    const date = new Date(Number(day.slice(0, 4)), Number(day.slice(5, 7)) - 1, Number(day.slice(8)), 12)
    return date.toLocaleDateString(Qt.locale(), format)
}

function longDate(day) {
    return dateText(day, Qt.locale().dateFormat(0))
}

// The long date without its weekday, wherever the locale puts it.
function plainDate(day) {
    return dateText(day, Qt.locale().dateFormat(0).replace(/[\s,]*dddd[\s,]*/, ""))
}

function monthTitle(day) {
    return dateText(day, "MMMM yyyy")
}

// The month of a week, or both months when the week crosses into the next one.
function weekTitle(first, last) {
    if (first.slice(0, 7) === last.slice(0, 7)) return monthTitle(first)
    return dateText(first, first.slice(0, 4) === last.slice(0, 4) ? "MMM" : "MMM yyyy") + " – " + dateText(last, "MMM yyyy")
}

// A local moment such as "2026-03-09T08:30", without the date when it is today.
function momentText(moment, today) {
    const day = moment.slice(0, 10)
    return (day === today ? "" : dateText(day, Qt.locale().dateFormat(1)) + " ") + moment.slice(11)
}

function eventTime(event) {
    const last = event.all_day ? event.end_date : Layout.lastDay(event)
    if (event.all_day)
        return longDate(event.start_date) + (last === event.start_date ? "" : " – " + longDate(last)) + ", all day"
    if (last === event.start_date) return longDate(event.start_date) + ", " + event.start_time + " – " + event.end_time
    return longDate(event.start_date) + ", " + event.start_time + " – " + longDate(event.end_date) + ", " + event.end_time
}

function repeatText(event) {
    if (!event.series) return ""
    if (!event.repeat) return "Part of a series"
    return "Every " + event.repeat.every + (event.repeat.until ? " until " + plainDate(event.repeat.until) : "")
}

function editText(edit) {
    if (!edit) return ""
    if (edit.state === "conflict") return edit.theirs ? EDITS.conflict.text : "Deleted elsewhere"
    const text = EDITS[edit.state].text
    return text.replace("Change", {create: "New event", update: "Change", delete: "Deletion"}[edit.operation])
}

function title(event) {
    return event.title || "No title"
}

// What a screen reader says for an event.
function spoken(event) {
    return [title(event), eventTime(event), editText(event.edit)].filter(Boolean).join(", ")
}

function count(number, one, many) {
    return number + " " + (number === 1 ? one : many)
}

// The helper refuses these events, so Edit and Delete are not offered.
function canChange(event) {
    return !event.view_only && event.edit?.operation !== "delete" && event.edit?.state !== "conflict"
}
