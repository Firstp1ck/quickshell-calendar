"""SQLite storage: accounts, calendars, confirmed events, and the outbox of edits.

`event` holds only what a provider confirmed. The outbox has no link to it, so
refreshing or removing calendars cannot touch an unsent edit.
"""
from contextlib import contextmanager, nullcontext, suppress
import json
import os
from pathlib import Path
import sqlite3
import model
from locks import AccountsLock, SendLock

# White text stays readable on each of these (contrast of at least 4.5:1).
ACCOUNT_COLORS = ("#0b8043", "#0277bd", "#ad1457", "#b34700", "#3f51b5", "#546e7a", "#7b1fa2", "#5f6b00")
BUSY_SECONDS = 5
# A bar cannot wait long for its text.
READER_BUSY_SECONDS = 1
DATABASE = "calendar.sqlite3"
ACCOUNTS_LOCK_SECONDS = 25
SERIES_BUSY = "Another edit of this event or its series is still open. Finish that one first."

_INSTANT = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z"
_DATE = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"

MIGRATIONS = ((
    # Every revision is a new value of this one counter, so a number is never used twice.
    "CREATE TABLE counter (id INTEGER PRIMARY KEY CHECK (id = 1), value INTEGER NOT NULL)",
    "INSERT INTO counter VALUES (1, 0)",
    # `id` stands for one GOA ID, provider and identity together, so another identity is another account.
    """CREATE TABLE account (
        id TEXT PRIMARY KEY,
        goa_id TEXT NOT NULL,
        provider TEXT NOT NULL CHECK (provider IN ('google', 'ms_graph')),
        identity TEXT NOT NULL,
        label TEXT NOT NULL,
        color TEXT NOT NULL CHECK (color GLOB '#[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
        present INTEGER NOT NULL DEFAULT 1 CHECK (present IN (0, 1)),
        calendar_on INTEGER NOT NULL CHECK (calendar_on IN (0, 1)),
        enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
        attention INTEGER NOT NULL CHECK (attention IN (0, 1)),
        -- Whether the provider answered in the last sync, whatever it said. Null when that was not found out.
        online INTEGER CHECK (online IN (0, 1)),
        synced_at TEXT,
        problem TEXT,
        revision INTEGER NOT NULL,
        state TEXT NOT NULL GENERATED ALWAYS AS (CASE
            WHEN NOT present THEN 'removed' WHEN NOT calendar_on THEN 'off_in_goa'
            WHEN NOT enabled THEN 'off' ELSE 'active' END) VIRTUAL
    )""",
    """CREATE TABLE calendar (
        id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES account ON DELETE CASCADE,
        provider_calendar_id TEXT NOT NULL,
        name TEXT NOT NULL,
        writable INTEGER NOT NULL CHECK (writable IN (0, 1)),
        main INTEGER NOT NULL CHECK (main IN (0, 1)),
        visible INTEGER NOT NULL DEFAULT 1 CHECK (visible IN (0, 1)),
        revision INTEGER NOT NULL,
        UNIQUE (account_id, provider_calendar_id)
    )""",
    f"""CREATE TABLE event (
        key TEXT PRIMARY KEY,
        calendar_id TEXT NOT NULL REFERENCES calendar ON DELETE CASCADE,
        provider_event_id TEXT NOT NULL,
        version TEXT NOT NULL,
        all_day INTEGER NOT NULL,
        starts TEXT NOT NULL,
        ends TEXT NOT NULL,
        zone TEXT,
        title TEXT NOT NULL,
        location TEXT NOT NULL,
        notes TEXT NOT NULL,
        notes_formatted INTEGER NOT NULL CHECK (notes_formatted IN (0, 1)),
        series_id TEXT,
        view_only TEXT,
        notes_view_only TEXT,
        guests INTEGER NOT NULL,
        organizer TEXT,
        link TEXT,
        create_id TEXT,
        reminders TEXT NOT NULL CHECK (json_valid(reminders) AND json_type(reminders) = 'array'
            AND substr(reminders, 2, length(reminders) - 2) NOT GLOB '*[^-0-9,]*'),
        UNIQUE (calendar_id, provider_event_id),
        CHECK ((all_day = 0 AND starts GLOB '{_INSTANT}' AND ends GLOB '{_INSTANT}' AND starts <= ends)
            OR (all_day = 1 AND starts GLOB '{_DATE}' AND ends GLOB '{_DATE}' AND starts < ends))
    )""",
    "CREATE INDEX event_series ON event (calendar_id, series_id)",
    """CREATE TABLE event_month (
        event_key TEXT NOT NULL REFERENCES event ON DELETE CASCADE,
        month TEXT NOT NULL,
        PRIMARY KEY (event_key, month)
    ) WITHOUT ROWID""",
    """CREATE TABLE coverage (
        calendar_id TEXT NOT NULL REFERENCES calendar ON DELETE CASCADE,
        month TEXT NOT NULL,
        read_at TEXT NOT NULL,
        stale INTEGER NOT NULL DEFAULT 0 CHECK (stale IN (0, 1)),
        PRIMARY KEY (calendar_id, month)
    ) WITHOUT ROWID""",
    # `target` holds one open entry per event. `sent` is set while a request may have reached the provider, which
    # left at `sent_at`. `send_again` is the user's permission to repeat a create with an unclear result.
    # `needs_send` marks edits of an account that was added again; only the user's Send clears it.
    """CREATE TABLE outbox (
        operation_id TEXT PRIMARY KEY,
        target TEXT NOT NULL UNIQUE,
        series TEXT,
        account_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        identity TEXT NOT NULL,
        account_label TEXT NOT NULL,
        provider_calendar_id TEXT NOT NULL,
        calendar_name TEXT NOT NULL,
        operation TEXT NOT NULL CHECK (operation IN ('create', 'update', 'delete')),
        scope TEXT NOT NULL CHECK (scope IN ('event', 'series')),
        provider_event_id TEXT,
        create_id TEXT,
        base_version TEXT,
        base TEXT,
        wanted TEXT,
        sent TEXT,
        sent_at TEXT,
        send_again INTEGER NOT NULL DEFAULT 0 CHECK (send_again IN (0, 1)),
        then_delete INTEGER NOT NULL DEFAULT 0 CHECK (then_delete IN (0, 1)),
        needs_send INTEGER NOT NULL DEFAULT 0 CHECK (needs_send IN (0, 1)),
        state TEXT NOT NULL CHECK (state IN ('waiting', 'sending', 'failed', 'conflict')),
        code TEXT,
        message TEXT,
        theirs TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((operation = 'create') = (create_id IS NOT NULL)),
        CHECK ((operation = 'create') = (provider_event_id IS NULL)),
        CHECK ((operation = 'create') = (base IS NULL)),
        CHECK ((operation = 'create') = (base_version IS NULL)),
        CHECK ((operation = 'delete') = (wanted IS NULL)),
        CHECK (state != 'conflict' OR (operation != 'create' AND sent IS NULL)),
        CHECK (sent IS NULL OR (json_valid(sent) AND json_type(sent) = 'object')),
        CHECK ((sent IS NULL) = (sent_at IS NULL)),
        CHECK (send_again = 0 OR (operation = 'create' AND sent IS NOT NULL)),
        CHECK (theirs IS NULL OR state = 'conflict'),
        CHECK (then_delete = 0 OR (operation != 'delete' AND sent IS NOT NULL))
    )""",
    "CREATE INDEX outbox_series ON outbox (series)",
    # Accepted operations are kept for good, so that a repeated Save never changes anything.
    # A confirmed new event also keeps its first version, for an editor that was opened before.
    """CREATE TABLE operation (
        id TEXT PRIMARY KEY,
        target TEXT NOT NULL,
        confirmed_version TEXT,
        repeating INTEGER NOT NULL DEFAULT 0 CHECK (repeating IN (0, 1))
    )""",
), (
    # Reminders that were shown. No link to `event`, so refreshing a month never repeats one.
    """CREATE TABLE reminded (
        event_key TEXT NOT NULL,
        starts TEXT NOT NULL,
        minutes INTEGER NOT NULL,
        PRIMARY KEY (event_key, starts, minutes)
    ) WITHOUT ROWID""",
), (
    # More providers. SQLite can change a check only with a new table. See _migrate() for the rows that point to it.
    """CREATE TABLE new_account (
        id TEXT PRIMARY KEY,
        goa_id TEXT NOT NULL,
        provider TEXT NOT NULL CHECK (provider IN ('google', 'ms_graph', 'owncloud', 'webdav')),
        identity TEXT NOT NULL,
        label TEXT NOT NULL,
        color TEXT NOT NULL CHECK (color GLOB '#[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
        present INTEGER NOT NULL DEFAULT 1 CHECK (present IN (0, 1)),
        calendar_on INTEGER NOT NULL CHECK (calendar_on IN (0, 1)),
        enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
        attention INTEGER NOT NULL CHECK (attention IN (0, 1)),
        -- Whether the provider answered in the last sync, whatever it said. Null when that was not found out.
        online INTEGER CHECK (online IN (0, 1)),
        synced_at TEXT,
        problem TEXT,
        revision INTEGER NOT NULL,
        state TEXT NOT NULL GENERATED ALWAYS AS (CASE
            WHEN NOT present THEN 'removed' WHEN NOT calendar_on THEN 'off_in_goa'
            WHEN NOT enabled THEN 'off' ELSE 'active' END) VIRTUAL
    )""",
    """INSERT INTO new_account (id, goa_id, provider, identity, label, color, present, calendar_on, enabled, attention,
        online, synced_at, problem, revision)
        SELECT id, goa_id, provider, identity, label, color, present, calendar_on, enabled, attention,
        online, synced_at, problem, revision FROM account ORDER BY rowid""",
    "DROP TABLE account",
    "ALTER TABLE new_account RENAME TO account",
))

# A request without an answer may be carried out by the provider for this long after it left.
ARRIVAL_LIMIT = model.timedelta(minutes=10)
ACTIVE = "EXISTS (SELECT 1 FROM account WHERE account.id = outbox.account_id AND account.state = 'active')"
SENDABLE = f"state = 'waiting' AND NOT needs_send AND {ACTIVE}"


class StoreError(RuntimeError):
    pass


class Outdated(RuntimeError):
    """A read result no longer applies and must be dropped."""


class Refused(ValueError):
    """The stored state does not allow this change."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def data_folder():
    return Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "quickshell-calendar"


def prepare_folder(folder):
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


def choices(entry):
    """What the user can pick for a conflict, besides discarding the edit."""
    if entry["state"] != "conflict":
        return []
    if entry["theirs"] is None:
        return ["create_again"] if entry["operation"] == "update" and entry["scope"] == "event" else []
    return ["delete_anyway" if entry["operation"] == "delete" else "keep_mine", "keep_theirs"]


class Store:
    """One connection. Use one Store per thread."""

    def __init__(self, folder):
        self.folder = prepare_folder(folder)
        path = self.folder / DATABASE
        # SQLite gives its -wal and -shm files the mode of the database file. Never open that file here: closing it
        # would drop the locks of every other Store in this process, and another process could remove the WAL in use.
        with suppress(FileExistsError):
            os.mknod(path, 0o600)
        path.chmod(0o600)
        self.db = sqlite3.connect(path, timeout=BUSY_SECONDS, isolation_level=None)
        try:
            self.db.row_factory = sqlite3.Row
            self._migrate()
            self.db.execute("PRAGMA foreign_keys = ON")
            if self.db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                self.db.execute("PRAGMA journal_mode = WAL")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def _migrate(self):
        """Bring the database up to date. Foreign keys are off, so a replaced table does not take its calendars and events along."""
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == len(MIGRATIONS):
            return
        self.db.execute("PRAGMA foreign_keys = OFF")
        with self._write():
            # Another process may have finished the migration while this one waited.
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise StoreError("The database was written by a newer version of this app.")
            for statements in MIGRATIONS[version:]:
                for statement in statements:
                    self.db.execute(statement)
            self.db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")

    @contextmanager
    def _write(self, begin="BEGIN IMMEDIATE"):
        self.db.execute(begin)
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def _snapshot(self):
        # Inside a change, reading already has one state of the database.
        return nullcontext() if self.db.in_transaction else self._write("BEGIN")

    def _one(self, query, *values):
        row = self.db.execute(query, values).fetchone()
        return dict(row) if row else None

    def _all(self, query, *values):
        return [dict(row) for row in self.db.execute(query, values)]

    # Noticing changes

    def data_version(self):
        """A number that differs when another connection changed the database since the last call."""
        return self._one("PRAGMA data_version")["data_version"]

    def marks(self):
        """For each kind of data the window shows, a value that differs when it has to be asked for again."""
        with self._snapshot():
            outbox = self._all("SELECT operation_id, account_id, state, code, needs_send, updated_at FROM outbox ORDER BY 1")
            calendars = self._all("""SELECT calendar.id, name, writable, main, visible, state FROM calendar
                JOIN account ON account.id = account_id ORDER BY 1""")
            # Storing a read and queueing or finishing an edit give the calendar a new revision.
            revisions = self._all("SELECT id, revision, writable, visible FROM calendar ORDER BY 1")
            return {"events": (revisions, outbox), "calendars": calendars, "accounts": (self.accounts(), outbox)}

    def edit_counts(self):
        return self._one("""SELECT count(*) FILTER (WHERE state = 'sending' OR state = 'waiting' AND NOT needs_send) AS waiting,
            count(*) FILTER (WHERE state = 'waiting' AND needs_send) AS held,
            count(*) FILTER (WHERE state = 'failed') AS failed, count(*) FILTER (WHERE state = 'conflict') AS conflicts
            FROM outbox""")

    # Programs outside the window: hover timeline and reminders

    def upcoming(self, first, end, zone):
        """The events of range() that will take place: not those deleted here or elsewhere, or of inactive accounts."""
        active = {row["id"] for row in self.accounts() if row["state"] == "active"}
        gone = lambda entry: entry["operation"] == "delete" or entry["then_delete"] \
            or entry["state"] == "conflict" and entry["theirs"] is None
        return [event for event in self.range(first, end, zone)[0]
                if event["account_id"] in active and not (event["entry"] and gone(event["entry"]))]

    def unclaimed(self, event, minutes):
        """Those of the reminder times `minutes` that were not claimed yet for this start of the event."""
        names = self._names(event)
        claimed = {row["minutes"] for row in self._all("SELECT event_key, minutes FROM reminded WHERE starts = ?", event["starts"])
                   if row["event_key"] in names}
        return [each for each in minutes if each not in claimed]

    def _names(self, event):
        """Every key the event has or had: a new event gets another one when it was sent, a new series one per date."""
        keys = {event["key"], self._follow(event["key"])}
        if event["series_id"]:
            keys.add(self._series_key(event))
        marks = ", ".join("?" * len(keys))
        return keys | {row["id"] for row in self._all(f"SELECT id FROM operation WHERE target IN ({marks})", *keys)}

    def claim_reminders(self, copies, zone, forget_before):
        """Mark due reminders as shown. Return the event as it is now, or None when there is nothing to show.

        `copies` has pairs of an event and its due minutes: the same event in different calendars. A time that was
        shown for one of them counts for all. They were read earlier, so whether each still takes place at this time
        is checked again here.
        """
        with self._write():
            found, shown = [], set()
            for event, minutes in copies:
                current = self._current(event, zone)
                if current:
                    due = [each for each in minutes if each in (current["reminders"] or ())]
                    left = self.unclaimed(current, due)
                    shown |= set(due) - set(left)
                    found.append((current, left))
            self.db.executemany("INSERT INTO reminded VALUES (?, ?, ?)",
                                [(current["key"], current["starts"], each) for current, left in found for each in left])
            self.db.execute("DELETE FROM reminded WHERE starts < ?", (forget_before,))
            news = [current for current, left in found if set(left) - shown]
            return next((each for each in news if each["location"]), news[0] if news else None)

    def _current(self, event, zone):
        """The event as it is now, or None when it no longer takes place at this time."""
        day = model.date.fromisoformat(model.local_times(event, zone)["start_date"])
        names = self._names(event)
        # The days beside it cover clocks that go back over midnight.
        same = [each for each in self.upcoming((day - model.DAY).isoformat(), (day + 2 * model.DAY).isoformat(), zone)
                if each["starts"] == event["starts"] and names & self._names(each)]
        # Two dates of one series can start together; then the key decides.
        return next((each for each in same if each["key"] == event["key"]), same[0] if same else None)

    # Accounts and calendars

    def accounts(self):
        """Known accounts. A removed one is listed only while it has open edits. `goa_id` is for Goa.token()."""
        return self._all("""SELECT id, goa_id, provider, label, color, attention, state, synced_at, problem, online FROM account
            WHERE present OR EXISTS (SELECT 1 FROM outbox WHERE account_id = account.id)
            ORDER BY present DESC, label, id""")

    def refresh_accounts(self, fetch):
        """Store what `fetch` returns, GOA's complete list. Return whether anything changed."""
        with AccountsLock(self.folder, ACCOUNTS_LOCK_SECONDS):
            return self.apply_accounts(fetch())

    def apply_accounts(self, listed):
        """Store GOA's complete answer. Return whether anything changed. Use refresh_accounts() for live answers."""
        with self._write():
            before = self._all(self._ACCOUNTS)
            present = {model.key(each["goa_id"], each["provider"], each["identity"]): each for each in listed}
            for row in before:
                if row["id"] not in present:
                    self.db.execute("UPDATE account SET present = 0 WHERE id = ?", (row["id"],))
            for account_id, account in present.items():
                # Edits of an account that comes back wait for Send, also under the same ID.
                self.db.execute("""UPDATE outbox SET needs_send = 1
                    WHERE account_id IN (SELECT id FROM account WHERE id = ? AND NOT present)""", (account_id,))
                self.db.execute("""INSERT INTO account (id, goa_id, provider, identity, label, color, calendar_on, attention, revision)
                    VALUES (:id, :goa_id, :provider, :identity, :label, :color, :calendar_on, :attention, :revision)
                    ON CONFLICT (id) DO UPDATE SET label = :label, calendar_on = :calendar_on,
                        attention = :attention, present = 1""",
                                {**account, "id": account_id, "color": self._account_color(account_id, account),
                                 "revision": self._next_revision()})
            self._offer_to_added_accounts()
            # The removed row kept the color; the added account has taken it over.
            self.db.execute("""DELETE FROM account WHERE NOT present
                AND EXISTS (SELECT 1 FROM account added WHERE added.present
                    AND added.provider = account.provider AND added.identity = account.identity)
                AND NOT EXISTS (SELECT 1 FROM outbox WHERE account_id = account.id)""")
            after = self._all(self._ACCOUNTS)
            states = {row["id"]: row["state"] for row in before}
            for row in after:
                if states.get(row["id"]) != row["state"]:
                    self._account_changed(row["id"])
            return before != after

    _ACCOUNTS = "SELECT id, label, color, attention, state FROM account ORDER BY id"

    def _next_revision(self):
        return self._one("UPDATE counter SET value = value + 1 RETURNING value")["value"]

    def _account_changed(self, account_id):
        """Make every read that is still under way outdated, and drop events of an inactive account."""
        self.db.execute("UPDATE account SET revision = ? WHERE id = ?", (self._next_revision(), account_id))
        self.db.execute("UPDATE calendar SET revision = ? WHERE account_id = ?", (self._next_revision(), account_id))
        for table in ("event", "coverage"):
            self.db.execute(f"""DELETE FROM {table} WHERE calendar_id IN (SELECT calendar.id FROM calendar
                JOIN account ON account.id = account_id WHERE account.id = ? AND state != 'active')""", (account_id,))

    def _account_color(self, account_id, account):
        earlier = self._one("""SELECT color FROM account WHERE id = ?1
            OR (NOT present AND provider = ?2 AND identity = ?3) ORDER BY id = ?1 DESC, id DESC""",
                            account_id, account["provider"], account["identity"])
        if earlier:
            return earlier["color"]
        used = [row["color"] for row in self._all("SELECT color FROM account")]
        return min(ACCOUNT_COLORS, key=used.count)

    def _offer_to_added_accounts(self):
        """Move edits of a removed account to the same account added again. The user has to send them.

        An entry in `sending` moves later, once its result is known or recover() found it abandoned.
        """
        for entry in self._entries("state != 'sending'"):
            same = self._all("SELECT id FROM account WHERE present AND provider = ? AND identity = ?",
                             entry["provider"], entry["identity"])
            if len(same) != 1 or same[0]["id"] == entry["account_id"]:
                continue
            target, series = self._place(entry, same[0]["id"])
            if self._collides(entry, target, series):
                self._update(entry, code="series_busy", message=SERIES_BUSY)
                continue
            blocked = entry["code"] == "series_busy" and entry["state"] != "failed"
            self._update(self._move(entry, same[0]["id"], target, series), needs_send=1,
                         **({"code": None, "message": None} if blocked else {}))

    def _place(self, entry, account_id=None):
        """The target and series an entry has in an account, by default its own."""
        place = (account_id or entry["account_id"], entry["provider_calendar_id"])
        if entry["operation"] == "create":
            return entry["operation_id"], None
        return model.key(*place, entry["provider_event_id"]), self._series_of(place, entry["base"], entry["scope"])

    def _move(self, entry, account_id, target, series):
        if target != entry["target"]:
            self.db.execute("UPDATE operation SET target = ? WHERE target = ?", (target, entry["target"]))
        return self._update(entry, account_id=account_id, target=target, series=series)

    def _collides(self, entry, target, series):
        """Whether another open entry excludes this one: the same event, or a whole series and one of its dates."""
        return bool(self._one("""SELECT 1 FROM outbox WHERE operation_id != ?1
            AND (target = ?2 OR (series = ?3 AND (scope = 'series' OR ?4 = 'series')))""",
                              entry["operation_id"], target, series, entry["scope"]))

    def set_account_enabled(self, account_id, enabled, lock):
        """Switch an account on or off here. The send lock keeps this apart from a running send."""
        self._need(lock)
        with self._write():
            found = self.db.execute("UPDATE account SET enabled = ? WHERE id = ? AND present", (enabled, account_id))
            if not found.rowcount:
                raise Refused("not_found", "This account no longer exists.")
            self._account_changed(account_id)

    def record_sync(self, account_id, problem=None, answered=False):
        """Store the end of a sync pass: its time when it succeeded, otherwise a problem code.

        `answered` tells that the provider gave any answer, also a refusal.
        """
        online = True if answered or problem is None else False if problem == "offline" else None
        with self._write():
            self.db.execute("""UPDATE account SET problem = ?1, online = ?4, synced_at = CASE WHEN ?1 IS NULL THEN ?2 ELSE synced_at END,
                attention = attention OR ?1 IS 'sign_in_needed' WHERE id = ?3""", (problem, model.now(), account_id, online))

    def calendars(self):
        return self._all("""SELECT calendar.id, account_id, provider_calendar_id, name, color, writable, main, visible, state
            FROM calendar JOIN account ON account.id = account_id
            WHERE present ORDER BY label, account_id, main DESC, name, calendar.id""")

    def account_revision(self, account_id):
        """Read this before asking for the calendar list, and pass it to replace_calendars()."""
        row = self._one("SELECT revision FROM account WHERE id = ? AND state = 'active'", account_id)
        if row is None:
            raise Outdated("The account is not active.")
        return row["revision"]

    def replace_calendars(self, account_id, listed, revision):
        """Store the provider's complete calendar list. Visibility stays. Raise Outdated for an old list."""
        with self._write():
            if self.account_revision(account_id) != revision:
                raise Outdated("The account changed since this read began.")
            known = {row["id"] for row in self._all("SELECT id FROM calendar WHERE account_id = ?", account_id)}
            for item in listed:
                calendar_id = model.key(account_id, item["provider_calendar_id"])
                self.db.execute("""INSERT INTO calendar (id, account_id, provider_calendar_id, name, writable, main, revision)
                    VALUES (:id, :account_id, :provider_calendar_id, :name, :writable, :main, :revision)
                    ON CONFLICT (id) DO UPDATE SET name = :name, writable = :writable, main = :main""",
                                {**item, "id": calendar_id, "account_id": account_id, "revision": self._next_revision()})
                known.discard(calendar_id)
            for calendar_id in known:
                self.db.execute("DELETE FROM calendar WHERE id = ?", (calendar_id,))
            self.db.execute("UPDATE account SET revision = ? WHERE id = ?", (self._next_revision(), account_id))

    def set_calendar_visible(self, calendar_id, visible):
        with self._write():
            if not self.db.execute("UPDATE calendar SET visible = ? WHERE id = ?", (visible, calendar_id)).rowcount:
                raise Refused("not_found", "This calendar no longer exists.")

    # Confirmed events

    def calendar_revision(self, calendar_id):
        """Read this before a range is requested, and pass it to replace_months()."""
        row = self._one("""SELECT calendar.revision FROM calendar JOIN account ON account.id = account_id
            WHERE calendar.id = ? AND state = 'active'""", calendar_id)
        if row is None:
            raise Outdated("The calendar no longer exists or its account is not active.")
        return row["revision"]

    def replace_months(self, calendar_id, months, events, revision, read_at=None):
        """Store one complete read of `months`, everything the provider returned for them.

        Raise Outdated when an edit, a switch-off or another read came in between.
        """
        with self._write():
            if self.calendar_revision(calendar_id) != revision:
                raise Outdated("The calendar changed since this read began.")
            place = self._one("SELECT account_id, provider_calendar_id FROM calendar WHERE id = ?", calendar_id)
            members = {row["event_key"] for row in self._all("""SELECT event_key, month FROM event_month
                JOIN event ON event.key = event_key WHERE calendar_id = ?""", calendar_id) if row["month"] in months}
            overlapping = self._overlapping(calendar_id, months)
            stale, found = set(), set()
            for event in events:
                inside = [month for month in model.months_of(event) if month in months]
                if not inside:
                    continue
                key = model.key(*place.values(), event["provider_event_id"])
                stored = self._one("SELECT starts, ends FROM event WHERE key = ?", key)
                others = self._months(key) - set(months)
                if stored and (stored["starts"], stored["ends"]) != (event["starts"], event["ends"]):
                    stale |= others | set(model.months_of(event))
                self._put(calendar_id, key, event, others.union(inside))
                found.add(key)
            for key in (members | overlapping) - found:
                others = self._months(key) - set(months)
                if key in overlapping:
                    # It was deleted or moved, so what the other months show of it is wrong too.
                    stale |= others
                if key in overlapping or not others:
                    self.db.execute("DELETE FROM event WHERE key = ?", (key,))
                else:
                    # A later read found it at another time, or it lies on the edge of these months.
                    self._set_months(key, others)
            self.db.executemany("UPDATE coverage SET stale = 1 WHERE calendar_id = ? AND month = ?",
                                [(calendar_id, month) for month in stale])
            self.db.executemany("INSERT OR REPLACE INTO coverage (calendar_id, month, read_at) VALUES (?, ?, ?)",
                                [(calendar_id, month, read_at or model.now()) for month in months])
            self.db.execute("UPDATE calendar SET revision = ? WHERE id = ?", (self._next_revision(), calendar_id))

    def _overlapping(self, calendar_id, months):
        """The stored events that a read of `months` has to return again.

        One that just touches the limit is left out, because the provider may not return it.
        """
        found = set()
        for month in months:
            first, end = model.month_range(month)
            found |= {row["key"] for row in self._all("""SELECT key FROM event WHERE calendar_id = ?
                AND CASE WHEN all_day THEN starts || 'T00:00:00Z' ELSE starts END < ?
                AND CASE WHEN all_day THEN ends || 'T00:00:00Z' ELSE ends END > ?""", calendar_id, end, first)}
        return found

    def _put(self, calendar_id, key, event, months):
        columns = ("key", "calendar_id", *model.EVENT_FIELDS)
        # An event read on its own may not say its reminders, so the known ones stay until the next range is read.
        known = self._one("SELECT reminders FROM event WHERE key = ?", key)
        reminders = event["reminders"]
        if reminders is None:
            reminders = json.loads(known["reminders"]) if known else []
        values = {**event, "key": key, "calendar_id": calendar_id, "reminders": json.dumps(reminders, separators=(",", ":"))}
        self.db.execute(f"""INSERT INTO event ({", ".join(columns)}) VALUES ({", ".join(":" + c for c in columns)})
            ON CONFLICT (key) DO UPDATE SET {", ".join(f"{c} = :{c}" for c in model.EVENT_FIELDS)}""", values)
        self._set_months(key, months)

    def _months(self, key):
        return {row["month"] for row in self._all("SELECT month FROM event_month WHERE event_key = ?", key)}

    def _set_months(self, key, months):
        self.db.execute("DELETE FROM event_month WHERE event_key = ?", (key,))
        self.db.executemany("INSERT INTO event_month VALUES (?, ?)", [(key, month) for month in months])

    def unread(self, months, before=""):
        """Shown calendars and months that were never read, not since `before`, or have to be read again."""
        found = []
        for month in months:
            found += [(row["id"], month) for row in self._all("""SELECT calendar.id FROM calendar
                JOIN account ON account.id = account_id
                LEFT JOIN coverage ON calendar_id = calendar.id AND month = ?
                WHERE state = 'active' AND visible AND (read_at IS NULL OR stale OR read_at < ?) ORDER BY calendar.id""",
                                                             month, before)]
        return found

    def stale(self, months):
        """Calendars and months of active accounts that have to be read again, because an edit or a move changed them."""
        return [(row["calendar_id"], row["month"]) for row in self._all("""SELECT calendar_id, month FROM coverage
            WHERE stale ORDER BY calendar_id, month""") if row["month"] in months]

    def _read_again(self, calendar_id):
        self.db.execute("UPDATE coverage SET stale = 1 WHERE calendar_id = ?", (calendar_id,))

    def range(self, first, end, zone, before=""):
        """Events on the local days from `first` up to but not including `end`, with open edits drawn over them.

        Return the events and the coverage, which has what unread() finds for these days. Each event also has `key`, `calendar_id`, `color`,
        `repeat` and `entry`, the open outbox entry or None.
        """
        with self._snapshot():
            # One more day on each side, because a series edit can move an event into the range.
            low = (model.date.fromisoformat(first) - 2 * model.DAY).isoformat()
            high = (model.date.fromisoformat(end) + 2 * model.DAY).isoformat()
            shown = {row["key"]: self._event(row) for row in self._all(self._EVENTS + """
                WHERE state = 'active' AND visible AND starts < ? AND ends >= ?""", high, low)}
            # A single date is drawn after its series, so that its own edit stays visible.
            for entry in sorted(self._entries(), key=lambda entry: entry["scope"] != "series"):
                calendar = self._entry_calendar(entry)
                if calendar["visible"] == 0:
                    continue
                if entry["scope"] == "series" and entry["operation"] != "create":
                    for key, event in shown.items():
                        if event["series_id"] and self._series_key(event) == entry["target"]:
                            shown[key] = self._over_series(entry, event)
                    continue
                if entry["operation"] == "create" and entry["sent"]:
                    shown = {key: event for key, event in shown.items() if not self._is_created(entry, event)}
                shown[entry["target"]] = self._over(entry)
            months = model.months_between(first, end)
            events = [event for event in shown.values() if model.overlaps(event, first, end, zone)]
            unread = self.unread(months, before)
            oldest = self._one(f"""SELECT min(read_at) AS read_at FROM coverage JOIN calendar ON calendar.id = calendar_id
                JOIN account ON account.id = account_id
                WHERE state = 'active' AND visible AND month IN ({", ".join("?" * len(months))})""", *months)
            return events, {"complete": not unread, "unread": unread, **oldest}

    _EVENTS = """SELECT event.*, color, writable, account_id, provider_calendar_id FROM event
        JOIN calendar ON calendar.id = calendar_id JOIN account ON account.id = account_id"""

    @staticmethod
    def _event(row):
        event = {**row, "repeat": None, "entry": None}
        for name in ("all_day", "notes_formatted"):
            event[name] = bool(event[name])
        event["reminders"] = json.loads(event["reminders"])
        if not event.pop("writable"):
            event["view_only"] = "read_only_calendar"
        return event

    def find(self, key):
        """One event as the window shows it, or None. The ID of a sent new event finds the stored event."""
        with self._snapshot():
            key = self._follow(key)
            entry = self._entry_at(key)
            if entry:
                return self._over(entry)
            row = self._one(self._EVENTS + " WHERE key = ?", key)
            return self._event(row) if row else None

    def current(self, key):
        """One event as range() draws it, or None. The ID or key of a series finds its first stored date."""
        found = self.find(key)
        if found is None:
            series = self._follow(key)
            dates = self._all(self._EVENTS + " WHERE series_id IS NOT NULL ORDER BY starts, key")
            first = next((each["key"] for each in dates if self._series_key(each) == series), None)
            return first and self.current(first)
        if found["entry"] or not found["series_id"]:
            return found
        entry = self._entry_at(self._series_key(found))
        return self._over_series(entry, found) if entry else found

    def _follow(self, key):
        return self.accepted(key) or key

    def series_event(self, event, series):
        """The series of a date from find(), as read from the provider, in the shape of find()."""
        place = {name: event[name] for name in ("calendar_id", "account_id", "provider_calendar_id", "color")}
        return {**series, **place, "key": self._series_key(event), "repeat": None, "entry": None}

    def date_of_series(self, key):
        """The key of any stored date of the series with this key, or None."""
        return next((event["key"] for event in self._all(self._EVENTS + " WHERE series_id IS NOT NULL")
                     if self._series_key(event) == key), None)

    def _series_key(self, event):
        return model.key(event["account_id"], event["provider_calendar_id"], event["series_id"])

    def _entry_calendar(self, entry):
        return self._one("""SELECT calendar.id, visible, color, state FROM account LEFT JOIN calendar
            ON account_id = account.id AND provider_calendar_id = ? WHERE account.id = ?""",
                         entry["provider_calendar_id"], entry["account_id"])

    def _over(self, entry):
        """The event of an entry with the wanted fields drawn over what is stored."""
        row = self._one(self._EVENTS + " WHERE key = ?", entry["target"])
        if row:
            event = self._event(row)
        else:
            # The account row stays as long as it has open edits; its calendar may be gone.
            calendar = self._entry_calendar(entry)
            event = {"repeat": None, "key": entry["target"], "color": calendar["color"],
                     "calendar_id": None if calendar["state"] == "removed" else calendar["id"],
                     "account_id": entry["account_id"], "provider_calendar_id": entry["provider_calendar_id"],
                     **(entry["base"] or {**model.EVENT_DEFAULTS, "provider_event_id": None, "version": ""})}
        return {**event, **(entry["wanted"] or {}), "entry": entry}

    @staticmethod
    def _over_series(entry, event):
        """One date with a change of its series drawn over it. What the date has of its own stays until it is read again."""
        base, wanted = entry["base"], entry["wanted"] or {}
        event = {**event, "entry": entry, **{name: wanted[name] for name in (*model.TEXTS, "reminders")
                                             if name in wanted and event[name] == base[name]}}
        if "starts" in wanted and not event["all_day"] and model.is_zone(wanted["zone"]):
            walls = lambda times: [model.datetime.fromisoformat(model.local_minute(times[name], wanted["zone"]))
                                   for name in ("starts", "ends")]
            old, new, own = walls(base), walls(wanted), walls(event)
            if own[0].time() != old[0].time() or own[1] - own[0] != old[1] - old[0]:
                return event
            minutes = [int((after - before).total_seconds() // 60) for before, after in zip(old, new)]
            try:
                event["starts"], event["ends"] = model.shift_series(event["starts"], event["ends"],
                                                                    wanted["zone"], *minutes)
            except model.Invalid:
                # This one date cannot be moved, so it keeps the time the provider confirmed.
                pass
        return event

    @staticmethod
    def _is_created(entry, event):
        """Whether a stored event is the one an unconfirmed create made at the provider."""
        same_place = all(event[name] == entry[name] for name in ("account_id", "provider_calendar_id"))
        return same_place and entry["create_id"] in (event["create_id"], event["provider_event_id"], event["series_id"])

    def unconfirmed_series(self, calendar_id):
        """The create IDs of new repeating events that may have reached the provider."""
        return {row["create_id"] for row in self._all("""SELECT create_id FROM outbox
            JOIN calendar USING (account_id, provider_calendar_id)
            WHERE calendar.id = ? AND operation = 'create' AND json_extract(sent, '$.repeat') IS NOT NULL""", calendar_id)}

    # Outbox: what the user asks for

    def edits(self):
        """Every event with an open edit, oldest edit first, in the shape of range()."""
        with self._snapshot():
            return [self._over(entry) for entry in self._entries()]

    def _entries(self, condition="1", *values):
        return [self._entry(row) for row in
                self._all(f"SELECT * FROM outbox WHERE {condition} ORDER BY created_at, operation_id", *values)]

    @staticmethod
    def _entry(row):
        if row is None:
            return None
        for name in ("base", "wanted", "sent", "theirs"):
            row[name] = json.loads(row[name]) if row[name] is not None else None
        return row

    def _entry_at(self, target):
        return self._entry(self._one("SELECT * FROM outbox WHERE target = ?", target))

    def _entry_of(self, operation_id):
        return self._entry(self._one("SELECT * FROM outbox WHERE operation_id = ?", operation_id))

    def _update(self, entry, **values):
        """Write changed columns and return the entry as stored."""
        operation_id = values.get("operation_id", entry["operation_id"])
        values["updated_at"] = model.now()
        for name in ("base", "wanted", "sent", "theirs"):
            if values.get(name) is not None:
                values[name] = json.dumps(values[name], ensure_ascii=False)
        self.db.execute(f"UPDATE outbox SET {', '.join(f'{name} = ?' for name in values)} WHERE operation_id = ?",
                        (*values.values(), entry["operation_id"]))
        return self._entry_of(operation_id)

    def _remove(self, entry):
        self.db.execute("DELETE FROM outbox WHERE operation_id = ?", (entry["operation_id"],))

    def accepted(self, operation_id):
        """The key of an operation that was accepted before, or None."""
        row = self._one("SELECT target FROM operation WHERE id = ?", operation_id)
        return row and row["target"]

    def _accept(self, operation_id, target):
        self.db.execute("INSERT INTO operation (id, target) VALUES (?, ?)", (operation_id, target))

    def _outdate_reads(self, entry):
        self.db.execute("UPDATE calendar SET revision = ? WHERE account_id = ? AND provider_calendar_id = ?",
                        (self._next_revision(), entry["account_id"], entry["provider_calendar_id"]))

    def queue_create(self, operation_id, calendar_id, wanted):
        """Store a new event. Return its key."""
        with self._write():
            if known := self.accepted(operation_id):
                return known
            place = self._writable(calendar_id)
            _check_reminders(place["provider"], wanted, new=True)
            self._accept(operation_id, operation_id)
            self._insert(operation_id, operation_id, place, operation="create", create_id=operation_id, wanted=wanted)
            return operation_id

    def queue_update(self, operation_id, key, seen, fields, zone, scope="event", series=None):
        """Store what the user changed between `seen`, the event object they opened, and `fields`. Return the key.

        For a whole series without an open edit, `series` is the series as loaded, with its `key` and `calendar_id`.
        """
        with self._write():
            if known := self.accepted(operation_id):
                return known
            key = self._follow(key)
            entry = self._edit_of_scope(key, scope, seen)
            if entry and (entry["operation"] == "delete" or entry["then_delete"]):
                raise Refused("pending_delete", "This event is waiting to be deleted. Discard that first.")
            if entry and entry["state"] == "conflict":
                raise Refused("conflict_open", "Choose a version of this event first.")
            base = self._over(entry) if entry else self._opened(key, seen, zone, scope, series)
            changed = (model.series_changes if scope == "series" else model.changes)(base, seen, fields, zone)
            if "repeat" in changed and not (entry and entry["operation"] == "create" and entry["sent"] is None):
                raise Refused("repeat_fixed", "The repeat rule of an existing event cannot be changed.")
            if entry:
                _check_reminders(entry["provider"], changed, new=entry["operation"] == "create" and entry["sent"] is None)
            self._accept(operation_id, key)
            if entry:
                self._merge(entry, changed)
            elif changed:
                self._open(operation_id, key, base, scope, "update", changed)
            return key

    def _merge(self, entry, changed):
        wanted = {**entry["wanted"], **changed}
        if entry["operation"] == "update" and entry["sent"] is None:
            row = self._one(self._EVENTS + " WHERE key = ?", entry["target"])
            wanted = _without_unchanged(wanted, entry["base"], self._event(row) if row else entry["base"])
            if not wanted:
                self._remove(entry)
                self._outdate_reads(entry)
                return
        self._update(self._retry(entry), wanted=wanted)
        self._outdate_reads(entry)

    def _retry(self, entry):
        """Let a failed entry go again, unless another open edit still excludes it."""
        if entry["state"] != "failed":
            return self._update(entry, code=None, message=None)
        target, series = self._place(entry)
        if self._collides(entry, target, series):
            return self._update(entry, code="series_busy", message=SERIES_BUSY)
        entry = self._move(entry, entry["account_id"], target, series)
        return self._update(entry, state="waiting", code=None, message=None)

    def queue_delete(self, operation_id, key, seen, zone, scope="event", series=None):
        """Store a delete. A new event that was never sent just goes away. Return the event's key."""
        with self._write():
            if known := self.accepted(operation_id):
                return known
            key = self._follow(key)
            entry = self._edit_of_scope(key, scope, seen)
            if entry and entry["state"] == "conflict":
                raise Refused("conflict_open", "Choose a version of this event first.")
            if entry is None:
                base = self._opened(key, seen, zone, scope, series)
                self._accept(operation_id, key)
                self._open(operation_id, key, base, scope, "delete", None)
                return key
            self._accept(operation_id, key)
            self._outdate_reads(entry)
            if entry["operation"] == "create" and entry["sent"] is None:
                self._remove(entry)
                return key
            entry = self._retry(entry)
            if entry["operation"] != "delete":
                self._update(entry, **({"then_delete": 1} if entry["sent"] is not None
                                       else {"operation": "delete", "wanted": None}))
            return key

    def has_edit(self, key):
        return self._entry_at(self._follow(key)) is not None

    def _edit_of_scope(self, key, scope, seen):
        """The open edit with this key, or None. A request for one date never changes the edit of a whole series."""
        entry = self._entry_at(key)
        if entry and entry["scope"] != scope:
            if seen.get("version") == "":
                raise Refused("changed_again", "The new series was saved in the meantime. Open one of its dates again.")
            raise Refused("bad_request", "The open edit of this event has another scope.")
        return entry

    def check_available(self, calendar_id):
        """Refuse when nothing can be known about the events of a calendar, so that none is taken for deleted."""
        calendar = self._one("SELECT state FROM calendar JOIN account ON account.id = account_id WHERE calendar.id = ?",
                             calendar_id)
        if calendar is None or calendar["state"] != "active":
            raise Refused("account_inactive", "The account or calendar of this event is not available.")

    def _check_deleted(self, seen):
        """Refuse a missing event as deleted only when its calendar was read since for the days it was shown on."""
        calendar_id = seen.get("calendar")
        if not isinstance(calendar_id, str):
            raise model.Invalid(None, "The opened event is incomplete.")
        self.check_available(calendar_id)
        first, last = (model.read_day(seen.get(name), name) for name in ("start_date", "end_date"))
        months = model.months_between(first.isoformat(), (last + model.DAY).isoformat())
        if not any(row["month"] in months for row in
                   self._all("SELECT month FROM coverage WHERE calendar_id = ?", calendar_id)):
            raise Refused("busy", "This calendar is being read again. Try again in a moment.")
        raise Refused("not_found", "This event no longer exists.")

    def _opened(self, key, seen, zone, scope, series):
        """The event the user opened, with the version they saw, never a newer one they did not see."""
        version = seen.get("version") if isinstance(seen, dict) else None
        if not isinstance(version, str):
            raise model.Invalid(None, "The opened event is incomplete.")
        if scope == "series":
            if series is None:
                raise Refused("changed_again", "The series changed. Open it again.")
            self.check_available(series["calendar_id"])
            if series["version"] != version:
                raise Refused("changed_again", "The series changed. Open it again.")
            return series
        # An event is stored under its own key; only a confirmed new event has a receipt with a version.
        receipt = self._one("SELECT * FROM operation WHERE target = ? AND confirmed_version IS NOT NULL", key)
        if version == "" and receipt and receipt["repeating"]:
            raise Refused("changed_again", "The new series was saved in the meantime. Open one of its dates again.")
        row = self._one(self._EVENTS + " WHERE key = ?", key)
        if row is None:
            self._check_deleted(seen)
        stored = self._event(row)
        if version == stored["version"]:
            return stored
        if version == "" and not receipt:
            raise Refused("changed_again", "This event was saved in the meantime. Open it again.")
        if stored["view_only"]:
            raise Refused("view_only", model.VIEW_ONLY[stored["view_only"]])
        base = model.as_seen(stored, seen, zone, version or receipt["confirmed_version"])
        return {**base, "calendar_id": stored["calendar_id"],
                "notes_view_only": stored["notes_view_only"] or base["notes_view_only"]}

    def _open(self, operation_id, key, event, scope, operation, wanted):
        place = self._writable(event["calendar_id"])
        if reason := model.protection(event, wanted):
            raise Refused("view_only", model.VIEW_ONLY[reason])
        _check_reminders(place["provider"], wanted or {})
        base = {name: event[name] for name in model.EVENT_FIELDS}
        series = self._series_of((place["account_id"], place["provider_calendar_id"]), base, scope)
        if self._collides({"operation_id": operation_id, "scope": scope}, key, series):
            raise Refused("series_busy", SERIES_BUSY)
        self._insert(operation_id, key, place, operation=operation, scope=scope, series=series, wanted=wanted,
                     provider_event_id=base["provider_event_id"], base=base, base_version=base["version"])

    @staticmethod
    def _series_of(place, base, scope):
        series_id = base["provider_event_id"] if scope == "series" else base["series_id"]
        return model.key(*place, series_id) if series_id else None

    def _writable(self, calendar_id):
        place = self._one("""SELECT account_id, provider, identity, label AS account_label, provider_calendar_id,
            name AS calendar_name, writable, state FROM calendar JOIN account ON account.id = account_id
            WHERE calendar.id = ?""", calendar_id)
        if place is None:
            raise Refused("not_found", "This calendar no longer exists.")
        if place.pop("state") != "active":
            raise Refused("account_inactive", "This account is switched off.")
        if not place.pop("writable"):
            raise Refused("view_only", model.VIEW_ONLY["read_only_calendar"])
        return place

    def _insert(self, operation_id, target, place, **values):
        now = model.now()
        entry = {"operation_id": operation_id, "target": target, "scope": "event", **place, "state": "waiting",
                 "created_at": now, "updated_at": now, **values}
        for name in ("base", "wanted"):
            if entry.get(name) is not None:
                entry[name] = json.dumps(entry[name], ensure_ascii=False)
        self.db.execute(f"INSERT INTO outbox ({', '.join(entry)}) VALUES ({', '.join('?' * len(entry))})",
                        tuple(entry.values()))
        self._outdate_reads(entry)

    def resolve(self, operation_id, choice, shown_version, new_operation_id=None):
        """Apply the user's choice to exactly the version they saw. None means the event was deleted elsewhere."""
        with self._write():
            if new_operation_id and self.accepted(new_operation_id):
                return
            entry = self._entry_of(operation_id)
            if entry is None or entry["state"] != "conflict":
                raise Refused("not_found", "This conflict is already settled.")
            theirs = entry["theirs"]
            if shown_version != (theirs["version"] if theirs else None):
                raise Refused("changed_again", "The event changed again. Compare the versions once more.")
            if choice not in choices(entry) or (choice == "create_again") != (new_operation_id is not None):
                raise Refused("bad_request", "This choice is not available.")
            wanted = entry["wanted"]
            if choice == "keep_mine":
                wanted = _without_unchanged(wanted, theirs, theirs)
            if choice in ("keep_mine", "delete_anyway") and wanted != {} and (reason := model.protection(theirs, wanted)):
                raise Refused("view_only", model.VIEW_ONLY[reason])
            self._outdate_reads(entry)
            if choice == "keep_theirs" or wanted == {}:
                self._remove(entry)
            elif choice == "create_again":
                fields = {name: entry["base"][name] for name in (*model.TEXTS, *model.TIMES, "reminders")}
                if not fields["all_day"] and not model.is_zone(fields["zone"]):
                    fields["zone"] = model.local_zone()
                self._accept(new_operation_id, new_operation_id)
                self._update(entry, operation_id=new_operation_id, target=new_operation_id, series=None,
                             operation="create", create_id=new_operation_id, provider_event_id=None,
                             base=None, base_version=None, wanted={**fields, **wanted, "repeat": None},
                             state="waiting", code=None, message=None)
            else:
                self._update(entry, base=theirs, base_version=theirs["version"], wanted=wanted, theirs=None,
                             state="waiting", code=None, message=None)

    def discard(self, operation_id, lock):
        """Drop an edit. The send lock makes sure it is not being sent right now."""
        self._need(lock)
        with self._write():
            entry = self._entry_of(operation_id)
            if entry:
                self._remove(entry)
                self._outdate_reads(entry)
                if entry["sent"] is not None:
                    # The provider may have applied it, so only a read can tell what the event is now.
                    self._read_again(self._entry_calendar(entry)["id"])

    def allow_send(self, operation_ids):
        """The user pressed Send on held or failed edits. An excluded one stays failed and says why."""
        with self._write():
            for operation_id in operation_ids:
                entry = self._entry_of(operation_id)
                if entry and entry["state"] in ("waiting", "failed"):
                    unclear = entry["state"] == "failed" and entry["operation"] == "create" and entry["sent"] is not None
                    self._update(self._retry(entry), needs_send=0, send_again=int(unclear or entry["send_again"]))

    # Outbox: what the sender reports. Everything here needs the send lock, held since recover().

    def _need(self, lock):
        if not isinstance(lock, SendLock) or not lock.held or lock.path.parent.resolve() != self.folder.resolve():
            raise RuntimeError("The send lock of this folder is not held")

    def _sending(self, operation_id, lock):
        """The claimed entry, or None when the user removed it before anything was sent."""
        self._need(lock)
        entry = self._entry_of(operation_id)
        if entry and entry["state"] != "sending":
            raise RuntimeError("The entry is not claimed")
        return entry

    def recover(self, lock):
        """Take back entries left in `sending` by a crash. Call it first in every send pass."""
        self._need(lock)
        with self._write():
            self.db.execute("UPDATE outbox SET state = 'waiting' WHERE state = 'sending'")

    def sendable(self, account_id=None):
        """The edits that may be sent now, oldest first, of one account or of all."""
        return [row["operation_id"] for row in self._all(f"""SELECT operation_id FROM outbox
            WHERE {SENDABLE} AND account_id = coalesce(?, account_id) ORDER BY created_at, operation_id""", account_id)]

    def claim(self, operation_id, lock):
        """Mark an entry as being sent. Return None when it is gone or may not be sent.

        When the entry's `sent` is set, an earlier request may have arrived. Check that first.
        """
        self._need(lock)
        with self._write():
            claimed = self.db.execute(f"""UPDATE outbox SET state = 'sending', code = NULL, message = NULL
                WHERE operation_id = ? AND {SENDABLE}""", (operation_id,))
            return self._entry_of(operation_id) if claimed.rowcount else None

    def record_sent(self, operation_id, lock, checked=None):
        """Store the fields about to leave and return the entry to send, or None when nothing may be sent.

        `checked` is the entry the sender looked at. When the user deleted the event since then, nothing is recorded
        and the entry is returned as it is now. An entry with an earlier request can only be a create whose event was
        not found: it is repeated with the same fields, because either request may be the one that arrives.
        """
        with self._write():
            entry = self._sending(operation_id, lock)
            if entry and checked and (entry["operation"], entry["then_delete"]) != (checked["operation"], checked["then_delete"]):
                return entry
            if entry and entry["sent"] is not None and not (checked and checked["sent"] is not None and entry["operation"] == "create"):
                raise RuntimeError("An earlier request has to be checked first")
            recorded = self.db.execute(f"""UPDATE outbox SET sent = coalesce(sent, wanted, '{{}}'), sent_at = ?, send_again = 0
                WHERE operation_id = ? AND {ACTIVE}""", (model.now(), operation_id))
            return self._entry_of(operation_id) if recorded.rowcount else None

    def not_found(self, operation_id, lock, asked_at):
        """The provider had no event of a new one when it was asked at `asked_at`. Its request may still be carried out.

        Return the entry, or None when the user deleted the event and it cannot arrive any more.
        """
        with self._write():
            entry = self._sending(operation_id, lock)
            if entry and entry["then_delete"] and model.instant(asked_at) - model.instant(entry["sent_at"]) >= ARRIVAL_LIMIT:
                return self._unsent(entry)
            return entry

    def not_applied(self, operation_id, lock, found=None):
        """The last request changed nothing. `found` is the current event when only its version moved.

        Return the entry, or None when nothing is left to send.
        """
        with self._write():
            entry = self._unsent(self._sending(operation_id, lock))
            if entry and found:
                entry = self._update(entry, base=found, base_version=found["version"])
            return entry

    def _unsent(self, entry):
        """Clear the attempt, and turn the entry into the delete the user asked for meanwhile."""
        if entry is None:
            return None
        then_delete = entry["then_delete"]
        entry = self._update(entry, sent=None, sent_at=None, send_again=0, then_delete=0)
        if not then_delete:
            return entry
        if entry["operation"] == "create":
            self._remove(entry)
            self._outdate_reads(entry)
            return None
        return self._update(entry, operation="delete", wanted=None)

    def try_later(self, operation_id, lock, code, message):
        """A temporary problem. The request may have arrived, so `sent` stays."""
        with self._write():
            entry = self._sending(operation_id, lock)
            if entry:
                self._update(entry, state="waiting", code=code, message=message)

    def fail(self, operation_id, lock, code, message, unclear=False):
        """The provider refused the edit, or a check gave no clear answer. Only the user can send it again."""
        with self._write():
            entry = self._sending(operation_id, lock)
            if entry is None:
                return
            if entry["then_delete"] and not unclear:
                # The refused fields no longer matter; the delete has not been tried yet.
                entry = self._unsent(entry)
                if entry:
                    self._update(entry, state="waiting")
                return
            self._update(entry if unclear else self._unsent(entry), state="failed", code=code, message=message)

    def finish(self, operation_id, lock, event=None):
        """The provider applied the edit. `event` is its answer; None for a delete.

        Edits made while sending become an update or a delete based on the answer.
        """
        with self._write():
            entry = self._sending(operation_id, lock)
            if entry is None:
                return
            calendar = self._entry_calendar(entry)
            calendar_id = calendar["id"] if calendar["state"] == "active" else None
            self._outdate_reads(entry)
            self._remove(entry)
            if entry["operation"] == "delete":
                self._forget(calendar_id, entry)
                return
            place = (entry["account_id"], entry["provider_calendar_id"])
            key = model.key(*place, event["provider_event_id"])
            sent = entry["sent"] or {}
            repeating = entry["scope"] == "series" or bool(sent.get("repeat"))
            if repeating:
                # The answer is the series itself. Its dates come with the next read, and show the change until then.
                self._read_again(calendar_id)
                dates = self._all(self._EVENTS + " WHERE calendar_id = ? AND series_id = ?", calendar_id, event["provider_event_id"])
                for row in dates if entry["operation"] == "update" else ():
                    date = self._over_series({**entry, "wanted": sent}, self._event(row))
                    self._put(calendar_id, date["key"], date, self._months(date["key"]).union(model.months_of(date)))
            elif calendar_id:
                if key != entry["target"]:
                    self._forget(calendar_id, entry)
                self._put(calendar_id, key, event, model.months_of(event))
                if event["reminders"] is None:
                    self._read_again(calendar_id)
            if key != entry["target"]:
                self.db.execute("""UPDATE operation SET target = ?, confirmed_version = ?, repeating = ?
                    WHERE target = ?""", (key, event["version"], repeating, entry["target"]))
            later = {name: value for name, value in entry["wanted"].items() if value != sent.get(name)}
            if any(name in later for name in model.TIMES):
                later.update({name: entry["wanted"][name] for name in model.TIMES})
            if later or entry["then_delete"]:
                self._follow_up(entry, key, event, "series" if repeating else "event", later)

    def _follow_up(self, entry, key, event, scope, later):
        """Queue what the user changed while the entry was being sent."""
        place = {name: entry[name] for name in ("account_id", "provider", "identity", "account_label",
                                                "provider_calendar_id", "calendar_name", "created_at", "needs_send")}
        series = self._series_of((entry["account_id"], entry["provider_calendar_id"]), event, scope)
        blocked = {}
        if self._collides({**entry, "scope": scope}, key, series):
            # Both edits stay. This one waits, under its own key when the event already has an entry.
            blocked = {"state": "failed", "code": "series_busy", "message": SERIES_BUSY}
            if self._entry_at(key):
                key = entry["operation_id"]
                self.db.execute("UPDATE operation SET target = id WHERE id = ?", (key,))
        self._insert(entry["operation_id"], key, place, scope=scope, series=series,
                     operation="delete" if entry["then_delete"] else "update",
                     wanted=None if entry["then_delete"] else later, provider_event_id=event["provider_event_id"],
                     base=event, base_version=event["version"], **blocked)

    def _forget(self, calendar_id, entry):
        if entry["scope"] == "series":
            self.db.execute("DELETE FROM event WHERE calendar_id = ? AND series_id = ?",
                            (calendar_id, entry["provider_event_id"]))
        self.db.execute("DELETE FROM event WHERE key = ?", (entry["target"],))

    def conflict(self, operation_id, lock, theirs):
        """The event changed elsewhere. `theirs` is the version found, or None when it was deleted."""
        with self._write():
            entry = self._unsent(self._sending(operation_id, lock))
            if entry is None:
                return
            self._outdate_reads(entry)
            calendar = self._entry_calendar(entry)
            if theirs is None:
                self._forget(calendar["id"], entry)
                if entry["operation"] == "delete":
                    self._remove(entry)
                    return
            elif entry["scope"] == "event" and calendar["id"] and calendar["state"] == "active":
                self._put(calendar["id"], entry["target"], theirs, model.months_of(theirs))
            self._update(entry, state="conflict", theirs=theirs, code=None, message=None)


class ReadOnlyStore(Store):
    """A connection that never creates, migrates or changes the database."""

    def __init__(self, folder, earlier=False):
        """`earlier` also accepts a database that was not migrated yet, for edit_counts()."""
        self.folder = Path(folder)
        self.db = sqlite3.connect((self.folder / DATABASE).absolute().as_uri() + "?mode=ro", uri=True,
                                  timeout=READER_BUSY_SECONDS, isolation_level=None)
        try:
            self.db.row_factory = sqlite3.Row
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version != len(MIGRATIONS) and not (earlier and 0 < version < len(MIGRATIONS)):
                raise StoreError("The database belongs to another version of this app.")
        except BaseException:
            self.db.close()
            raise


def _check_reminders(provider, wanted, new=False):
    """Only Google can go back to the calendar's default, and Microsoft knows one reminder."""
    if provider == "google" or "reminders" not in wanted:
        return
    if wanted["reminders"] is None and not new:
        raise model.Invalid("reminders", "Choose a time or None. This event cannot go back to the calendar default.")
    if provider == "ms_graph" and len(wanted["reminders"] or []) > 1:
        raise model.Invalid("reminders", "Microsoft events can have only one reminder.")


def _without_unchanged(wanted, base, current):
    """Drop wanted fields that would change nothing. Times are kept or dropped together."""
    same = {name for name in wanted if name in base and wanted[name] == base[name] == current[name]}
    if not same.issuperset(name for name in model.TIMES if name in wanted):
        same -= set(model.TIMES)
    return {name: value for name, value in wanted.items() if name not in same}
