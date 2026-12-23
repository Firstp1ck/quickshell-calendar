"""March 2026 in Europe/Zurich with made-up events. The protocol fixtures show exactly this data."""
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "quickshell/calendar"))
from fake_busctl import account
import model
from store import Store

ZONE = "Europe/Zurich"
FIRST, END = "2026-02-23", "2026-04-06"
READ_AT = "2026-03-09T07:30:00Z"
MONTHS = ("2026-02", "2026-03", "2026-04")

ANNA, WORK, CLUB, OLD = "account_1700000001_0", "account_1700000002_0", "account_1700000003_0", "account_1700000004_0"
GOA_ACCOUNTS = [account(ANNA, identity="anna@example.com"),
                account(WORK, "ms_graph", "anna.meier@work.example.com"),
                account(CLUB, identity="club@example.com", attention=True)]
OLD_ACCOUNT = account(OLD, "ms_graph", "anna@old.example.com")

HOME, FAMILY = model.key(ANNA, "home"), model.key(ANNA, "family")
OFFICE, MATCHES, FORMER = model.key(WORK, "office"), model.key(CLUB, "matches"), model.key(OLD, "former")

# Operation IDs as the editor makes them: a UUID in hex.
CREATE, UPDATE, DELETE, FAILED, CONFLICT, GONE, HELD = (f"{number}" * 32 for number in "1234567")


def listed(each):
    """What Goa.accounts() returns for an account of the fake."""
    return {"account_id": each["id"], "provider": each["provider"], "identity": each["identity"], "label": each["label"],
            "attention": each["attention"], "calendar_on": not each["calendar_disabled"]}


def event(event_id, starts, ends, title, **more):
    all_day = len(starts) == 10
    return model.event(provider_event_id=event_id, version=f'"{event_id}-1"', all_day=all_day, starts=starts, ends=ends,
                       title=title, **{"zone": None if all_day else ZONE,
                                       "link": f"https://calendar.example.com/event/{event_id}", **more})


def utc(day, clock):
    """A March time in UTC while Zurich is one hour ahead."""
    return f"2026-{day}T{clock}:00Z"


def confirmed():
    """Events by calendar, as the providers would answer."""
    meetings = [event(f"team-{day}", utc(day, "08:00"), utc(day, "08:45"), "Team meeting", series_id="team",
                      notes="Join online: room 4", notes_view_only="online_meeting", guests=6, location="Online")
                for day in ("03-02", "03-09", "03-16", "03-23")]
    return {
        HOME: [
            event("ski", "2026-02-27", "2026-03-04", "Ski week", location="Davos"),
            event("night", utc("03-06", "21:00"), utc("03-07", "01:00"), "Night train to Hamburg"),
            event("dentist", utc("03-11", "14:00"), utc("03-11", "14:45"), "Dentist", location="Bahnhofstrasse 1"),
            event("dinner", utc("03-13", "18:00"), utc("03-13", "21:00"), "Dinner with Lea", guests=2,
                  notes="Bring the <b>photos</b>", notes_formatted=True),
            event("library", "2026-03-18", "2026-03-19", "Return library books"),
            event("parcel", utc("03-20", "09:00"), utc("03-20", "09:30"), "Pick up parcel"),
            event("run", "2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", "Night run"),
        ],
        FAMILY: [
            event("birthday", "2026-03-10", "2026-03-11", "Birthday Tim"),
            event("concert", utc("03-10", "18:30"), utc("03-10", "20:30"), "School concert"),
            event("easter", "2026-04-03", "2026-04-07", "Easter weekend"),
        ],
        OFFICE: [
            *meetings,
            event("planning", utc("03-10", "08:00"), utc("03-10", "09:30"), "Quarter planning", location="Room 2"),
            event("review", utc("03-10", "09:00"), utc("03-10", "10:00"), "Design review"),
            event("interview", utc("03-10", "09:15"), utc("03-10", "09:45"), "Interview",
                  view_only="other_organizer", organizer="Jonas Keller", guests=4),
            event("budget", utc("03-12", "13:00"), utc("03-12", "14:00"), "Budget draft", location="Room 1"),
            event("workshop", utc("03-17", "08:00"), utc("03-17", "16:00"), "Workshop", location="Room 5"),
            event("training", utc("03-24", "12:00"), utc("03-24", "15:00"), "Safety training"),
        ],
        MATCHES: [
            event("match", utc("03-14", "13:00"), utc("03-14", "15:00"), "Home match", location="Sports hall"),
            event("camp", "2026-03-20", "2026-03-23", "Training camp"),
        ],
    }


def seed(folder):
    """Fill a new store in `folder` with the sample month."""
    with patch("model.now", return_value=READ_AT), Store(folder) as store:
        store.apply_accounts([listed(each) for each in (*GOA_ACCOUNTS, OLD_ACCOUNT)])
        calendar = lambda name, title, writable=True, main=False: {
            "provider_calendar_id": name, "name": title, "writable": writable, "main": main}
        store.replace_calendars(ANNA, [calendar("home", "Home", main=True), calendar("family", "Family")])
        store.replace_calendars(WORK, [calendar("office", "Office", main=True)])
        store.replace_calendars(CLUB, [calendar("matches", "Matches", writable=False)])
        store.replace_calendars(OLD, [calendar("former", "Former job", main=True)])
        for calendar_id, events in confirmed().items():
            for month in MONTHS:
                store.replace_month(calendar_id, month, [each for each in events if month in model.months_of(each)],
                                    store.writes(calendar_id))
        for account_id in (ANNA, WORK):
            store.record_sync(account_id)
        store.record_sync(CLUB, "sign_in_needed")
        _queue_edits(store)
        store.apply_accounts([listed(each) for each in GOA_ACCOUNTS])
    return folder


def _queue_edits(store):
    find = lambda calendar_id, event_id: store.find(model.key(*calendar_id, event_id))
    office, home = (WORK, "office"), (ANNA, "home")
    course = {"title": "Pottery course", "location": "Studio 3", "notes": "", "all_day": False,
              "starts": utc("03-19", "17:00"), "ends": utc("03-19", "19:00"), "zone": ZONE,
              "repeat": {"every": "week", "until": "2026-05-28"}}
    store.queue_create(CREATE, HOME, course)
    store.queue_update(UPDATE, find(home, "dentist"), {"all_day": False, "starts": utc("03-11", "15:00"),
                                                       "ends": utc("03-11", "15:45"), "zone": ZONE})
    store.queue_delete(DELETE, find(home, "library"))
    store.queue_update(FAILED, find(office, "budget"), {"title": "Budget 2027"})
    store.fail(FAILED, "refused", "The provider refused this change.")
    store.queue_update(CONFLICT, find(office, "workshop"), {"title": "Workshop with Bern", "location": "Room 7"})
    theirs = event("workshop", utc("03-17", "09:00"), utc("03-17", "16:00"), "Workshop day", location="Room 6")
    store.conflict(CONFLICT, {**theirs, "version": '"workshop-2"'})
    store.queue_update(GONE, find(office, "training"), {"title": "Safety training, part 1"})
    store.conflict(GONE, None)
    handover = {"title": "Handover", "location": "", "notes": "", "all_day": False, "starts": utc("03-25", "10:00"),
                "ends": utc("03-25", "11:00"), "zone": ZONE, "repeat": None}
    store.queue_create(HELD, FORMER, handover)
