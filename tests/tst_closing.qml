import QtQuick
import QtTest
import "../quickshell/calendar"

Item {
    // Its own window, because the title bar and the window manager close the window and not the page.
    Component {
        id: ownWindow
        Window {
            id: outside
            readonly property App calendar: App {
                parent: outside.contentItem
                anchors.fill: parent
                clock: () => new Date(2026, 2, 10, 10, 20)
            }
            width: 680
            height: 500
            visible: true
        }
    }

    TestCase {
        name: "Closing"
        when: windowShown

        function test_closing_from_outside_asks_before_the_draft_goes_data() {
            return [{tag: "standalone", quits: true}, {tag: "scratchpad", quits: false}]
        }
        function test_closing_from_outside_asks_before_the_draft_goes(data) {
            const window = createTemporaryObject(ownWindow, this)
            const app = window.calendar
            app.quits = data.quits
            const editor = findChild(app, "editor")
            const close = () => {
                window.close()
                wait(20)
                return !window.visible
            }
            app.connected()
            app.receive({reply: app.newest.settings, ok: true, settings: app.settings, revision: "", installed: true})
            app.receive({reply: app.newest.calendars, ok: true, calendars: [
                {calendar: "home", account: "anna", name: "Home", color: "#0b8043", writable: true, visible: true}], default_calendar: "home"})
            app.addEvent("2026-03-12")
            findChild(app, "edit-title").text = "Choir"
            // Also when it is closed again while the question is open.
            for (let time = 0; time < 2; time++) compare([close(), app.page, editor.asking], [false, "editor", true])
            editor.back()
            app.receive({reply: app.newest.accounts, ok: true, goa_problem: null, accounts: [
                {account: "anna", label: "anna@example.com", provider: "google", state: "active", attention: false, synced_at: null, problem: null, color: "#0b8043", edits: []}]})
            editor.save()
            verify(app.saving)
            compare([close(), !!app.saving, editor.asking], [false, true, false])
            app.receive({reply: app.newest.save_event, ok: true, key: "new"})
            // Also a new event that was saved as it was offered.
            app.addEvent("2026-03-13")
            editor.save()
            compare([close(), editor.dirty, app.page], [false, false, "editor"])
            app.receive({reply: app.newest.save_event, ok: true, key: "new"})
            compare([app.page, close()], ["calendar", true])
        }
    }
}
