pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import "words.js" as Words

// One event, read-only, with the choices for its open edit.
FocusScope {
    id: view
    readonly property Theme theme: Theme {}
    property var event: null
    property string calendarName
    property string accountLabel
    property string provider
    property var copies: [] // the same event in other calendars, as {event, place}
    // The question at the bottom: "edit", "delete", "discard", "loading" or "delete-series".
    property string asking: ""
    property var series: null // the loaded series that "delete-series" is about
    property var openSeries: null // the series with its open edit, when the event has the edit of a whole series
    signal copyRequested(var event)
    signal editRequested(var event)
    signal deleteRequested(var event, bool whole) // confirmed; `event` is the series when `whole`
    signal seriesRequested(var event, string purpose) // "edit" or "delete"
    signal loadingCancelled()
    signal sendRequested(var event)
    signal discardRequested(var event)
    signal choiceMade(var event, string choice)
    signal linkRequested(var event)

    readonly property var edit: event?.edit ?? null
    readonly property bool wholeEdit: edit?.scope === "series"
    // Both versions are those of the series, but a date can have values of its own. The edit is the one that the choice confirms.
    readonly property var edited: !onlySeries ? event : openSeries ? Object.assign({}, openSeries, {edit: edit}) : null
    readonly property bool comparing: edit?.state === "conflict" && !!edit.theirs && !!edited
    // Who hears of keeping the user's version. Google does not tell guests about a reminder.
    readonly property string conflictWarning: {
        if (!comparing || !edit.choices.some(each => ["keep_mine", "delete_anyway"].includes(each))) return ""
        const quiet = provider === "google" && edit.operation === "update" && edit.changed.every(name => name === "reminders")
        return quiet ? "" : Words.guestText(edit.theirs)
    }
    readonly property string staysText: copies.length ? "It stays in " + Words.count(copies.length, "other calendar", "other calendars") + ". " : ""
    readonly property var questions: ({
        "edit": {text: "Change this date or the whole series?", answers: [["", "Cancel"], ["edit-series", "Whole series"], ["edit-date", "This date"]]},
        "delete": event && Words.isWholeSeries(event) ? deleteSeries(event) : event && Words.hasDates(event)
            ? {text: "Delete this date or the whole series? " + staysText + Words.guestText(event), answers: [["", "Cancel"], ["load-delete", "Whole series"], ["delete-date", "This date"]]}
            : {text: "Delete this event? " + staysText + (event ? Words.guestText(event) : ""), answers: [["", "Cancel"], ["delete-date", "Delete"]]},
        "delete-series": series ? deleteSeries(series) : null,
        "discard": {text: Words.discardText(edit), answers: [["", "Cancel"], ["discard", "Discard"]]},
        "loading": {text: "Loading the series…", answers: [["", "Cancel"]]}
    })
    // What the user is asked about. A question about an older state is void.
    readonly property string subject: JSON.stringify([event?.key, event?.version, event?.guests, edit?.operation_id])
    property string askedSubject
    onAskingChanged: askedSubject = subject
    onSubjectChanged: if (asking && asking !== "loading" && subject !== askedSubject) answer("")
    onEventChanged: if (!event) {
        body.contentY = 0
        asking = ""
    }
    function deleteSeries(event) {
        const value = event === series ? "delete-series" : "delete-whole"
        return {text: "Delete every date of this series? " + Words.guestText(event), answers: [["", "Cancel"], [value, "Delete series"]]}
    }
    // While an edit of the whole series is open, one of its dates cannot be changed on its own.
    readonly property bool onlySeries: !!event && wholeEdit && Words.hasDates(event)
    function askEdit() {
        if (onlySeries) seriesRequested(event, "edit")
        else if (Words.hasDates(event)) asking = "edit"
        else editRequested(event)
    }
    function askDelete() {
        if (onlySeries) seriesRequested(event, "delete")
        else asking = "delete"
    }
    function answer(value) {
        if (asking === "loading") loadingCancelled()
        asking = ""
        body.forceActiveFocus()
        if (value === "edit-date") editRequested(event)
        else if (value === "edit-series") seriesRequested(event, "edit")
        else if (value === "load-delete") seriesRequested(event, "delete")
        else if (value === "delete-date") deleteRequested(event, false)
        else if (value === "delete-series") deleteRequested(series, true)
        else if (value === "delete-whole") deleteRequested(event, true)
        else if (value === "discard") discardRequested(event)
    }
    function scroll(by) {
        body.contentY = Math.max(0, Math.min(body.contentHeight - body.height, body.contentY + by * theme.hour))
    }

    component Fact: RowLayout {
        id: fact
        property string name
        property string value
        visible: !!value
        spacing: view.theme.inset
        Layout.fillWidth: true
        LabelText {
            Layout.preferredWidth: 80
            Layout.alignment: Qt.AlignTop
            text: fact.name
            font.pixelSize: view.theme.button
            color: view.theme.muted
        }
        LabelText {
            objectName: "fact-" + fact.name.toLowerCase()
            Layout.fillWidth: true
            text: fact.value
            wrapMode: Text.Wrap
        }
    }
    component Remark: Rectangle {
        id: remark
        property string symbol
        property string text
        property color tone: view.theme.muted
        default property alias content: buttons.data
        visible: !!text
        Layout.fillWidth: true
        implicitHeight: Math.max(remarkText.implicitHeight, buttons.visible ? buttons.implicitHeight : 0) + 16
        radius: view.theme.unit
        color: "transparent"
        border.color: Qt.alpha(tone, 0.5)
        LabelText {
            x: 10
            anchors.verticalCenter: buttons.implicitWidth ? parent.verticalCenter : undefined
            y: 8
            text: remark.symbol
            color: remark.tone
        }
        LabelText {
            id: remarkText
            x: 34
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width - x - 10 - (buttons.implicitWidth ? buttons.implicitWidth + view.theme.gap : 0)
            text: remark.text
            wrapMode: Text.Wrap
            font.pixelSize: view.theme.button
        }
        Row {
            id: buttons
            anchors.right: parent.right
            anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            spacing: view.theme.unit
        }
    }

    Flickable {
        id: body
        objectName: "body"
        anchors.top: parent.top
        anchors.bottom: footer.top
        anchors.bottomMargin: view.theme.unit
        // The scroll bar takes the margin of the window.
        width: parent.width + view.theme.inset
        contentHeight: facts.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        focus: true
        activeFocusOnTab: true
        Accessible.role: Accessible.StaticText
        Accessible.focusable: true
        Accessible.name: view.event ? Words.spoken(view.event) : ""
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        ColumnLayout {
            id: facts
            width: view.width
            spacing: 12
            RowLayout {
                Layout.fillWidth: true
                spacing: 10
                Rectangle {
                    Layout.fillHeight: true
                    implicitWidth: view.theme.bar
                    color: view.event?.color ?? "transparent"
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 4
                    LabelText {
                        objectName: "title"
                        Layout.fillWidth: true
                        text: view.event ? Words.title(view.event) : ""
                        wrapMode: Text.Wrap
                        font.pixelSize: view.theme.heading
                        font.bold: true
                        font.strikeout: view.event?.edit?.operation === "delete"
                        color: view.theme.primary
                    }
                    LabelText {
                        objectName: "time"
                        Layout.fillWidth: true
                        text: view.event ? Words.eventTime(view.event) : ""
                        wrapMode: Text.Wrap
                    }
                }
            }
            Remark {
                objectName: "edit"
                symbol: Words.EDITS[view.event?.edit?.state]?.symbol ?? ""
                text: [Words.editText(view.event?.edit), view.event?.edit?.message].filter(Boolean).join(". ")
                tone: view.event?.edit?.state === "failed" ? view.theme.error
                    : view.event?.edit?.state === "conflict" ? view.theme.warning : view.theme.primary
                // The answers to a conflict stand below both versions.
                ActionButton {
                    objectName: "discard"
                    visible: !!view.edit && view.edit.state !== "sending" && !view.edit.choices.includes("keep_theirs")
                    implicitHeight: view.theme.strip
                    outlined: true
                    text: "Discard"
                    onClicked: view.asking = "discard"
                }
                ActionButton {
                    objectName: "send"
                    visible: Words.canSend(view.edit)
                    implicitHeight: view.theme.strip
                    outlined: true
                    selected: true
                    text: "Send"
                    onClicked: view.sendRequested(view.event)
                }
            }
            Remark {
                objectName: "viewOnly"
                symbol: "\uf023"
                text: view.event?.view_only?.message ?? ""
            }
            Loader {
                objectName: "versions"
                active: view.comparing
                visible: active
                Layout.fillWidth: true
                sourceComponent: Versions { event: view.edited }
            }
            Fact { name: "Where"; value: view.comparing ? "" : view.event?.location ?? "" }
            Fact { name: "Repeats"; value: view.event ? Words.repeatText(view.event) : "" }
            Fact { name: "Calendar"; value: Words.placeText(view.calendarName, view.accountLabel) }
            RowLayout {
                visible: view.copies.length > 0
                spacing: view.theme.inset
                Layout.fillWidth: true
                LabelText {
                    Layout.preferredWidth: 80
                    Layout.alignment: Qt.AlignTop
                    Layout.topMargin: 3
                    text: "Also in"
                    font.pixelSize: view.theme.button
                    color: view.theme.muted
                }
                Column {
                    id: places
                    Layout.fillWidth: true
                    spacing: 4
                    Repeater {
                        model: view.copies
                        ActionButton {
                            required property var modelData
                            required property int index
                            objectName: "copy-" + index
                            width: Math.min(implicitWidth, places.width)
                            implicitHeight: view.theme.strip
                            outlined: true
                            text: modelData.place
                            onClicked: {
                                const copy = modelData.event
                                // An open question or a loading series is about the event shown until now.
                                view.answer("")
                                body.contentY = 0
                                view.copyRequested(copy)
                            }
                        }
                    }
                }
            }
            Fact { name: "From"; value: view.event?.organizer ?? "" }
            Fact { name: "Guests"; value: view.event?.guests ? Words.count(view.event.guests, "person invited", "people invited") : "" }
            Fact {
                name: "Reminder"
                value: !view.comparing && view.event?.reminders?.length ? Words.reminderText(view.event.reminders, view.event.all_day) : ""
            }
            Fact { name: "Notes"; value: view.comparing ? "" : view.event?.notes ?? "" }
            Remark {
                objectName: "notesViewOnly"
                symbol: "\uf023"
                text: view.event?.view_only ? "" : view.event?.notes_view_only?.message ?? ""
            }
        }
    }
    Item {
        id: footer
        anchors.bottom: parent.bottom
        width: parent.width
        height: question.visible ? Math.max(question.implicitHeight, view.theme.control) : actions.implicitHeight
        Question {
            id: question
            readonly property var content: view.questions[view.asking] ?? null
            anchors.fill: parent
            text: content?.text ?? ""
            answers: (content?.answers ?? []).map(each => ({value: each[0], text: each[1]}))
            onAnswered: value => view.answer(value)
        }
    }
    RowLayout {
        id: actions
        readonly property bool changeable: !!view.event && Words.canChange(view.event)
        visible: !view.asking
        anchors.bottom: parent.bottom
        width: parent.width
        spacing: view.theme.unit
        ActionButton {
            objectName: "browser"
            visible: !!view.event?.link
            outlined: true
            text: "Open in browser"
            onClicked: view.linkRequested(view.event)
        }
        LabelText {
            objectName: "conflictWarning"
            Layout.fillWidth: true
            Layout.leftMargin: view.theme.unit
            Layout.rightMargin: view.theme.unit
            horizontalAlignment: Text.AlignRight
            text: view.conflictWarning
            wrapMode: Text.Wrap
            font.pixelSize: view.theme.small
            color: view.theme.warning
        }
        Repeater {
            model: view.edit?.state === "conflict" && view.edited ? view.edit.choices : []
            ActionButton {
                required property string modelData
                objectName: "choice-" + modelData
                outlined: true
                text: (view.wholeEdit
                    ? {keep_mine: "Keep my series", keep_theirs: "Keep their series", delete_anyway: "Delete series anyway"}
                    : {keep_mine: "Keep mine", keep_theirs: "Keep theirs", delete_anyway: "Delete anyway", create_again: "Create again"})[modelData]
                onClicked: view.choiceMade(view.event, modelData)
            }
        }
        ActionButton {
            objectName: "delete"
            visible: actions.changeable
            outlined: true
            text: "Delete"
            onClicked: view.askDelete()
        }
        ActionButton {
            objectName: "edit-button"
            visible: actions.changeable
            outlined: true
            selected: true
            text: "Edit"
            onClicked: view.askEdit()
        }
    }
}
