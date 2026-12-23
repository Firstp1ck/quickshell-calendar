# CalDAV accounts (Nextcloud and "Calendar, Contacts and Files")

**Problem:** GNOME Online Accounts also offers Nextcloud and general CalDAV accounts, but the calendar ignores them.
**Result:** both account types work like Google and Microsoft: read, add, edit, delete, repeating events, reminders, offline edits.

## Decisions

- Address, user name and password come from GNOME Online Accounts (`Calendar.Uri`, `Identity`, `GetPassword`) for each pass. The password stays in memory, like an access token, and is never stored or logged.
- The password goes only to the server of that account, over https with a valid certificate. Plain http works only for this computer. Redirects and links to another server are not followed. One exception: Apple spreads iCloud over several `icloud.com` hosts.
- A self-signed certificate is refused with its own message, also when it was accepted in GNOME.
- The app works out repeating events itself (`ical.py`), because servers differ in what they expand. A rule it does not know (hourly and shorter) shows the first date only, view-only.
- A change rewrites only the fields the user changed. Everything else in the calendar file stays as it was, and `If-Match` keeps a newer version from being overwritten.
- CalDAV has no default reminder. New events start with None.
- Changed and deleted dates of a series survive a new time of the series.

## Steps

1. `ical.py`: read and write calendar files, repeat rules, time zones, reminders. Compare the rules with `python-dateutil`.
2. `caldav.py` and `transport.py`: find calendars, read a range, create, change, delete.
3. `goa.py`, `sync.py`, `store.py` (database version 3 allows the new providers and keeps all data), `helper.py`.
4. Window: provider names, reminder choices, welcome text, warnings.
5. Tests with a local fake server, then a real check against Radicale and Nextcloud in containers.
6. Independent review of password handling, writes and the database update. Docs, full suite, AppImage build.

## Not part of this

Digest sign-in, Exchange, tasks, invitations (view-only as before).

## Problems

