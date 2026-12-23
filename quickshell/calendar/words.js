.pragma library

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
    const date = new Date(2000, 0, 1, 12)
    // The constructor takes the years 0 to 99 for 1900 to 1999.
    date.setFullYear(Number(day.slice(0, 4)), Number(day.slice(5, 7)) - 1, Number(day.slice(8)))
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
    const last = event.end_date
    if (event.all_day)
        return longDate(event.start_date) + (last === event.start_date ? "" : " – " + longDate(last)) + ", all day"
    if (last === event.start_date) return longDate(event.start_date) + ", " + event.start_time + " – " + event.end_time
    return longDate(event.start_date) + ", " + event.start_time + " – " + longDate(event.end_date) + ", " + event.end_time
}

// How a day looks in a text field: the locale's short date, always with numbers and a full year.
function dayFormat() {
    return Qt.locale().dateFormat(1).replace(/d+/, "dd").replace(/M+/, "MM").replace(/y+/, "yyyy")
}

function dayText(day) {
    return dateText(day, dayFormat())
}

// The day a user typed, also without a year or as 2026-03-10. Other text comes back as it is, and the helper refuses it.
function readDay(text, today) {
    const typed = text.trim()
    if (/^\d{4}-\d\d-\d\d$/.test(typed)) return typed
    const numbers = typed.match(/\d+/g) ?? []
    let order = dayFormat().match(/d+|M+|y+/g).map(part => part[0])
    if (numbers.length === 2) order = order.filter(part => part !== "y")
    if (numbers.length !== order.length) return typed
    const value = part => numbers[order.indexOf(part)]
    const year = numbers.length === 2 ? today.slice(0, 4) : value("y").length < 3 ? String(2000 + Number(value("y"))) : value("y")
    const day = year + "-" + value("M").padStart(2, "0") + "-" + value("d").padStart(2, "0")
    return isDay(day) ? day : typed
}

function isDay(text) {
    return /^\d{4}-\d\d-\d\d$/.test(text) && new Date(text + "T00:00:00Z").toJSON()?.slice(0, 10) === text
}

// The time a user typed, also as 9, 930 or 9.30. Other text comes back as it is.
function readTime(text) {
    const typed = text.trim()
    const parts = typed.match(/^(\d{1,2})[:.]?(\d\d)?$/)
    if (!parts) return typed
    const time = parts[1].padStart(2, "0") + ":" + (parts[2] ?? "00")
    return isTime(time) ? time : typed
}

function isTime(text) {
    return /^([01]\d|2[0-3]):[0-5]\d$/.test(text)
}

// The main calendar of a Google account has the address of the account as its name.
function placeText(calendar, account) {
    return [...new Set([calendar, account].filter(Boolean))].join("  /  ")
}

// The helper only knows the months it reads, so it cannot tell a deleted event from one that moved out of them.
const NOT_FOUND = "This event was deleted or moved to a date far away."

const REPEATS = {day: "Every day", week: "Every week", month: "Every month", year: "Every year"}
// The reminders the editor offers, in minutes before the start.
const REMINDERS = [0, 5, 10, 15, 30, 60, 120, 1440]

function reminderText(reminders, allDay) {
    if (!reminders) return "Calendar default"
    if (!reminders.length) return "None"
    const texts = reminders.map(minutes => oneReminder(minutes, allDay))
    // "10 minutes, 1 hour before"
    if (texts.every(text => text.endsWith(" before"))) return texts.map(text => text.slice(0, -7)).join(", ") + " before"
    return texts.join(", ")
}

function oneReminder(minutes, allDay) {
    if (allDay && !REMINDERS.includes(minutes)) {
        // An all-day event starts at midnight, so a clock time says more than hours.
        const days = Math.ceil(minutes / 1440)
        const left = days * 1440 - minutes
        const clock = readTime(Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0"))
        return (days > 0 ? count(days, "day", "days") + " before" : days < 0 ? count(-days, "day", "days") + " later" : "On the day") + " at " + clock
    }
    if (!minutes) return "At start"
    const size = Math.abs(minutes)
    const length = size % 1440 === 0 ? count(size / 1440, "day", "days")
        : size % 60 === 0 ? count(size / 60, "hour", "hours") : count(size, "minute", "minutes")
    return length + (minutes > 0 ? " before" : " after the start")
}

// The user is asked whether one date or the whole series is meant. A new series is still one event.
function hasDates(event) {
    return event.series && event.edit?.operation !== "create"
}

// An open edit of a whole series is listed as the series itself, which is none of its dates.
function isWholeSeries(event) {
    return event.edit?.scope === "series" && !event.series
}

function discardText(edit) {
    return edit?.operation === "create" ? "Throw this new event away?"
        : edit?.scope === "series" ? "Throw this change to the whole series away?" : "Throw this change away?"
}

function guestText(event) {
    return event.guests ? count(event.guests, "guest", "guests") + " will be notified." : ""
}

function repeatText(event) {
    if (!event.series) return ""
    if (!event.repeat) return "Part of a series"
    return REPEATS[event.repeat.every] + (event.repeat.until ? " until " + plainDate(event.repeat.until) : "")
}

function editText(edit) {
    if (!edit) return ""
    if (edit.state === "conflict") return !edit.theirs ? "Deleted elsewhere"
        : edit.operation === "delete" ? "Changed elsewhere, so it was not deleted" : EDITS.conflict.text
    const text = EDITS[edit.state].text
    return text.replace("Change", {create: "New event", update: "Change", delete: "Deletion"}[edit.operation])
}

const PROVIDERS = {google: "Google", ms_graph: "Microsoft", owncloud: "Nextcloud", webdav: "CalDAV"}

function isCalDav(provider) {
    return provider === "owncloud" || provider === "webdav"
}

function accountState(account, syncing, today) {
    if (account.state === "removed") return "removed from Online Accounts, " + count(account.edits.length, "change", "changes") + " left"
    if (account.state === "off") return "switched off here"
    if (account.state === "off_in_goa") return "calendar switched off in Online Accounts"
    if (account.attention) return "needs a new sign-in"
    const last = account.synced_at ? momentText(account.synced_at, today) : ""
    if (account.problem?.code === "offline") return "offline" + (last ? ", as of " + last : "")
    if (account.problem) return account.problem.message + (last ? " As of " + last + "." : "")
    if (!last) return syncing ? "reading…" : "not read yet"
    return "up to date, " + last
}

// Another open edit of the series has to go first.
function canSend(edit) {
    return ["held", "failed"].includes(edit?.state) && edit.code !== "series_busy"
}

// Edits that are not sent on their own, or not soon.
function stays(edit, account) {
    return account.state !== "active" || !["waiting", "sending"].includes(edit.state)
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

// `copies` are the same event in other calendars.
function copiesText(copies) {
    return copies.length ? "In " + (copies.length + 1) + " calendars" : ""
}

// The helper refuses these events, so Edit and Delete are not offered.
function canChange(event) {
    return !event.view_only && event.edit?.operation !== "delete" && event.edit?.state !== "conflict"
}
