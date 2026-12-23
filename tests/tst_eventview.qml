import QtQuick
import QtTest
import "../quickshell/calendar"
import "../quickshell/calendar/words.js" as Words

Item {
    width: 648
    height: 400
    EventView { id: view; anchors.fill: parent; calendarName: "Home"; accountLabel: "anna@example.com" }

    TestCase {
        id: checks
        name: "EventView"
        when: windowShown
        property var fixture: null
        SignalSpy { id: edits; target: view; signalName: "editRequested" }
        SignalSpy { id: deletes; target: view; signalName: "deleteRequested" }
        SignalSpy { id: copies; target: view; signalName: "copyRequested" }
        SignalSpy { id: cancels; target: view; signalName: "loadingCancelled" }
        SignalSpy { id: links; target: view; signalName: "linkRequested" }

        function initTestCase() {
            const request = new XMLHttpRequest()
            request.open("GET", Qt.resolvedUrl("fixtures/protocol/range.json"), false)
            request.send()
            verify(request.responseText, "Set QML_XHR_ALLOW_FILE_READ=1")
            fixture = JSON.parse(request.responseText).reply.events
        }
        function init() { for (const spy of [edits, deletes, links, copies, cancels]) spy.clear() }
        function open(title, changes) {
            view.event = Object.assign({}, fixture.find(event => event.title === title), changes)
            wait(20)
        }
        function part(name) { return findChild(view, name) }
        // The words of a remark, or null while it is hidden.
        function remark(name) { return part(name).visible ? part(name).text : null }

        function test_details_are_plain_text() {
            open("Dinner with Lea")
            compare(part("title").text, "Dinner with Lea")
            compare(part("fact-notes").text, "Bring the <b>photos</b>")
            compare(part("fact-notes").textFormat, Text.PlainText)
            compare(part("fact-guests").text, "2 people invited")
            compare(part("fact-calendar").text, "Home  /  anna@example.com")
            view.calendarName = "anna@example.com"
            compare(part("fact-calendar").text, "anna@example.com")
            view.calendarName = "Home"
            verify(part("time").text.endsWith("19:00 – 22:00"))
            verify(!part("fact-where").visible)
        }
        function test_end_at_midnight_names_the_next_day() {
            open("Dinner with Lea", {start_date: "2026-03-10", end_date: "2026-03-11", start_time: "22:00", end_time: "00:00"})
            const next = Words.longDate("2026-03-11")
            verify(part("time").text.endsWith(next + ", 00:00"), part("time").text)
            verify(Words.spoken(view.event).includes(next))
        }
        function test_buttons_ask_the_owner() {
            open("Dinner with Lea")
            mouseClick(part("edit-button"))
            mouseClick(part("browser"))
            mouseClick(part("delete"))
            compare([edits.count, deletes.count, links.count], [1, 0, 1])
            compare(part("question").text, "Delete this event? 2 guests will be notified.")
            tryVerify(() => part("answer-").activeFocus)
            mouseClick(part("answer-delete-date"))
            compare([deletes.count, deletes.signalArguments[0][1], view.asking], [1, false, ""])
            compare(edits.signalArguments[0][0].key, view.event.key)
        }
        function test_the_same_event_in_other_calendars() {
            view.parent.height = 640
            open("Dinner with Lea")
            view.copies = [{event: {key: "a"}, place: "Family"}, {event: {key: "b"}, place: "Club"}]
            wait(20)
            mouseClick(part("delete"))
            compare(part("question").text, "Delete this event? It stays in 2 other calendars. 2 guests will be notified.")
            // The question was about the event that is left.
            mouseClick(part("copy-1"))
            compare([copies.count, copies.signalArguments[0][0].key, view.asking, deletes.count], [1, "b", "", 0])
            view.asking = "loading"
            mouseClick(part("copy-0"))
            compare([copies.count, cancels.count, view.asking], [2, 1, ""])
            view.copies = []
            compare(part("copy-0"), null)
            view.parent.height = 400
        }
        function test_view_only_shows_the_reason() {
            open("Interview")
            compare(remark("viewOnly"), "Someone else organises this event.")
            compare(part("fact-from").text, "Jonas Keller")
            verify(!part("edit-button").visible && !part("delete").visible)
            verify(part("browser").visible)
        }
        function test_view_only_notes() {
            open("Team meeting")
            verify(remark("notesViewOnly").includes("online meeting"))
            compare(remark("viewOnly"), null)
            verify(part("edit-button").visible)
        }
        function test_open_edits_data() {
            return [
                {tag: "waiting", title: "Dentist", text: "Change waiting to be sent", editable: true},
                {tag: "new", title: "Pottery course", text: "New event waiting to be sent", editable: true},
                {tag: "failed", title: "Budget 2027", text: "Change not sent. The provider refused this change.", editable: true},
                {tag: "conflict", title: "Workshop with Bern", text: "Also changed elsewhere", editable: false},
                {tag: "gone", title: "Safety training, part 1", text: "Deleted elsewhere", editable: false},
                {tag: "deleting", title: "Return library books", text: "Deletion waiting to be sent", editable: false},
                {tag: "confirmed", title: "Birthday Tim", text: null, editable: true}
            ]
        }
        function test_open_edits(data) {
            open(data.title)
            compare(remark("edit"), data.text)
            compare(part("edit-button").visible, data.editable)
            compare(part("delete").visible, data.editable)
        }
        function test_every_edit_shows_its_message() {
            const edit = fixture.find(event => event.title === "Workshop with Bern").edit
            open("Workshop with Bern", {edit: Object.assign({}, edit, {code: "series_busy", message: "Another edit is open."})})
            compare(remark("edit"), "Also changed elsewhere. Another edit is open.")
        }
        function test_no_link_no_button() {
            open("Pottery course")
            verify(!part("browser").visible)
            verify(part("fact-repeats").text.startsWith("Every week until "))
        }
        function test_long_notes_scroll_above_the_buttons() {
            open("Dinner with Lea", {notes: Array.from({length: 60}, (_, line) => "Line " + line).join("\n")})
            const body = part("body")
            tryVerify(() => body.contentHeight > body.height)
            verify(body.y + body.height <= part("browser").mapToItem(view, 0, 0).y)
            view.scroll(1)
            verify(body.contentY > 0)
            view.scroll(1000)
            compare(body.contentY, body.contentHeight - body.height)
        }
    }
}
