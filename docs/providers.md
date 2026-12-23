# Measured behavior of Google Calendar and Microsoft Graph

How the calendar sends changes depends on these results. GOA stands for GNOME Online Accounts, which gives the
access tokens.

Measured on 2026-12-23 with GOA tokens in disposable calendars, one Google account and one Microsoft account.

| Behavior | Google Calendar v3 | Microsoft Graph v1.0 |
| --- | --- | --- |
| GOA token accepted | Yes | Yes |
| Outdated `PATCH` | 412, event unchanged | 412, event unchanged; also for occurrences and series |
| Outdated `DELETE` | 412 | **204, the event is deleted** |
| Same create sent twice | 409 | 201 with the same event |
| Same create after a delete | 409 | 201 with a new event |
| Reading a deleted event | 200 with `status: cancelled` | 404 |
| Deleting again | 410 `deleted` | 404 |
| `Europe/Zurich` | Accepted | Accepted in events, repeats and `Prefer`; 553 IANA names listed |
| All-day event read in UTC | Dates | Midnight on the same dates |
| Occurrence version tag | Same as the series; changes when another date changes | Own tag |
| Series time change | Undoes changed and deleted dates | Undoes changed and deleted dates |
| Series title change | Also overwrites a single changed title, keeps moved and deleted dates | Keeps single changes |
| Series place change | Keeps single changes | Keeps single changes |

Not measured: a repeated Microsoft create after a long time, series with custom zone names, events with guests, and shared calendars.

The app's own sending code was then run against both real accounts, in one disposable calendar each: 57 of 57 checks passed. They cover single, all-day and repeating events, reminders, special characters in notes, conflicts, lost answers, clock changes, and moving a Microsoft series that has a Windows zone name.

## CalDAV

Measured on 2026-12-23 with `caldav.py` against Nextcloud 35.0.4 and Radicale in containers, with one disposable calendar each: 24 of 24 checks passed on both. They cover finding the calendars, files from other programs, single, all-day and repeating events, one changed and one deleted date, moving a series, old versions, and reminders. For two ranges the dates were compared with those that the server works out itself (`expand`). Nextcloud takes a zone name that it does not know as UTC, although the file describes the zone. `ical.py` and Radicale follow the description.

Not measured: iCloud, Fastmail, mailbox.org and other hosted services, and events with invitations.
