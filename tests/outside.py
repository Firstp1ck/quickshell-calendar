"""One account with two calendars in a temporary folder, for the programs outside the window."""
from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "quickshell/calendar"))
from helper import event_reply
from locks import SendLock
import model
from store import Store

ZONE = "Europe/Zurich"
ANNA = {"goa_id": "account_1", "provider": "google", "identity": "anna@example.com", "label": "Anna",
        "attention": False, "calendar_on": True}
ANNA_ID = model.key(ANNA["goa_id"], ANNA["provider"], ANNA["identity"])
HOME, TEAM = model.key(ANNA_ID, "home"), model.key(ANNA_ID, "team")


def operation(number):
    return f"{number:032x}"


def event(event_id, starts, ends, title="Lunch", **more):
    all_day = len(starts) == 10
    return model.event(provider_event_id=event_id, version="1", all_day=all_day, starts=starts, ends=ends, title=title,
                       **{"zone": None if all_day else ZONE, **more})


def new_event(starts, ends, title="Hike", **more):
    return {"title": title, "location": "", "notes": "", "all_day": len(starts) == 10, "starts": starts, "ends": ends,
            "zone": None if len(starts) == 10 else ZONE, "repeat": None, **more}


def local(text, zone=ZONE):
    return datetime.fromisoformat(text).replace(tzinfo=model.zone_info(zone))


class OutsideCase(unittest.TestCase):
    """A home of its own, so that no test reads the user's data or settings."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        environment = patch.dict(os.environ, HOME=folder.name, TZ=ZONE, XDG_DATA_HOME=str(self.home / "data"),
                                 XDG_CONFIG_HOME=str(self.home / "config"), PATH=str(self.home / "bin"))
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("APPDIR", None)
        self.folder = self.home / "data/quickshell-calendar"

    def seed(self, *events, calendar=HOME, months=("2026-03",)):
        """Store one complete read of the months. The first call makes the database."""
        with Store(self.folder) as store:
            if not store.accounts():
                store.apply_accounts([ANNA])
                store.replace_calendars(ANNA_ID, [
                    {"provider_calendar_id": "home", "name": "Home", "writable": True, "main": True},
                    {"provider_calendar_id": "team", "name": "Team", "writable": True, "main": False}],
                    store.account_revision(ANNA_ID))
            store.replace_months(calendar, list(months), events, store.calendar_revision(calendar))

    def create(self, number, wanted):
        with Store(self.folder) as store:
            return store.queue_create(operation(number), HOME, wanted)

    def update(self, number, event_id, **changes):
        self._edit("queue_update", number, event_id, changes)

    def delete(self, number, event_id):
        self._edit("queue_delete", number, event_id)

    def deleted_elsewhere(self, number, event_id):
        """A changed event whose send found that it was deleted elsewhere."""
        self.update(number, event_id, title="Brunch")
        with Store(self.folder) as store, SendLock(self.folder) as lock:
            store.claim(operation(number), lock)
            store.conflict(operation(number), lock, None)

    def _edit(self, method, number, event_id, *changes):
        with Store(self.folder) as store:
            key = model.key(ANNA_ID, "home", event_id)
            seen = event_reply(store.find(key), ZONE)
            getattr(store, method)(operation(number), key, seen, *({**seen, **each} for each in changes), ZONE)

    def switch_off(self):
        with Store(self.folder) as store, SendLock(self.folder) as lock:
            store.set_account_enabled(ANNA_ID, False, lock)

    def hide(self, calendar=HOME):
        with Store(self.folder) as store:
            store.set_calendar_visible(calendar, False)

    def program(self, name, code):
        """Put a small Python program on the PATH, which has nothing else."""
        path = self.home / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!{sys.executable}\n{code}")
        path.chmod(0o755)
