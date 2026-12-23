"""Desktop notifications for due reminders. It reads the database once a minute and never the network."""
from datetime import datetime, time as clock, timedelta
from html import escape
import json
import locale
import sqlite3
import subprocess
import sys
import time
from agenda import local_now, plain, title
import config
from hostenv import host_environment
import model
from store import DATABASE, Store, StoreError, data_folder

# Google allows reminders up to four weeks before the start.
DAYS_AHEAD = 29
# Older starts are ignored, so their claims can be dropped a little later.
DAYS_BACK = 2
KEEP_DAYS = 4
LATE = timedelta(minutes=15)
SECONDS_PER_CALL = 10


class NotificationError(RuntimeError):
    """The text says what failed, never what was to be shown."""


class Desktop:
    """The notification service of the desktop."""

    def markup(self):
        """Whether the service reads markup in the body. Raise NotificationError when no service answers."""
        answer = self._run("busctl", "--user", "--json=short", "call", "org.freedesktop.Notifications",
                           "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "GetCapabilities")
        try:
            return "body-markup" in json.loads(answer)["data"][0]
        except (ValueError, KeyError, IndexError, TypeError):
            raise NotificationError("the notification service gave an unexpected answer") from None

    def show(self, heading, body, markup):
        if markup:
            body = escape(body, quote=False)
        # notify-send reads backslash escapes in the body, but not in the title.
        self._run("notify-send", "--app-name=Calendar", "--icon=quickshell-calendar", "--",
                  heading, body.replace("\\", "\\\\"))

    @staticmethod
    def _run(*command):
        try:
            result = subprocess.run(command, env=host_environment(), timeout=SECONDS_PER_CALL, check=True,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise NotificationError(f"{command[0]} is missing") from None
        except subprocess.TimeoutExpired:
            raise NotificationError(f"{command[0]} did not answer in time") from None
        except (OSError, subprocess.CalledProcessError):
            raise NotificationError(f"{command[0]} failed") from None
        return result.stdout


def start_of(event, zone):
    """The moment reminder times count from. An all-day event starts at local midnight."""
    if event["all_day"]:
        return datetime.combine(model.date.fromisoformat(event["starts"]), clock(), model.zone_info(zone))
    return model.instant(event["starts"])


def due(event, now, zone):
    """The reminder times, in minutes before the start, that have come and are not too late."""
    # Differences between moments in one zone ignore clock changes, so everything is counted in UTC.
    start, now = start_of(event, zone).astimezone(model.timezone.utc), now.astimezone(model.timezone.utc)
    if start < now - timedelta(days=DAYS_BACK):
        return []
    found = []
    # None is the calendar's default, which only the provider knows until the edit was sent.
    for minutes in event["reminders"] or ():
        if not -DAYS_BACK * 1440 <= minutes <= DAYS_AHEAD * 1440:
            continue
        moment = start - timedelta(minutes=minutes)
        # A reminder after the start gets the same 15 minutes from its own time.
        if moment <= now < max(start, moment) + LATE:
            found.append(minutes)
    return found


def text(event, now, zone):
    """When and where the event is."""
    times = model.local_times(event, zone)
    day = model.date.fromisoformat(times["start_date"])
    parts = [] if day == now.date() else [f"{day:%a %d %b}"]
    parts.append(times["start_time"] or "All day")
    return "\n".join(filter(None, (", ".join(parts), plain(event["location"]))))


def remind(folder, desktop, now, zone):
    """Show what is due now. Several due times of one event make one notification."""
    if not (folder / DATABASE).exists() or not config.load()[0].reminders:
        return
    today = now.date()
    with Store(folder) as store:
        events = store.upcoming((today - DAYS_BACK * model.DAY).isoformat(),
                                (today + DAYS_AHEAD * model.DAY).isoformat(), zone)
        waiting = [(event, minutes) for event in events if (minutes := store.unclaimed(event, due(event, now, zone)))]
        if not waiting:
            return
        # Without a service nothing is claimed, so a reminder waits for a desktop that is still starting.
        markup = desktop.markup()
        for event, minutes in sorted(waiting, key=lambda each: start_of(each[0], zone)):
            if store.claim_reminders(event, minutes, (today - KEEP_DAYS * model.DAY).isoformat()):
                # A failure ends this round. This reminder is lost, the unclaimed ones follow in the next minute.
                desktop.show(title(event), text(event, now, zone), markup)


def run(folder, desktop, now=local_now, sleep=time.sleep):
    """Check now and at each full minute. A sleep of at most one minute also notices wake-up and clock changes."""
    problem = None
    while True:
        before, problem = problem, None
        try:
            remind(folder, desktop, now(), model.local_zone())
        except NotificationError as exc:
            problem = str(exc)
        except (StoreError, OSError, RuntimeError, sqlite3.Error) as exc:
            # The text of these errors may hold event data.
            problem = f"reading the calendar failed: {type(exc).__name__}"
        if problem and problem != before:
            print(f"reminders not shown: {problem}", file=sys.stderr, flush=True)
        moment = now()
        sleep(60 - moment.second - moment.microsecond / 1e6)


def main():
    try:
        locale.setlocale(locale.LC_TIME, "")
    except locale.Error:
        pass
    run(data_folder(), Desktop())
