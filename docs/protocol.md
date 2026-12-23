# Helper protocol

The window talks to `helper.py` over its standard input and output. Each message is one JSON object on one line, in UTF-8. The files in `tests/fixtures/protocol/` hold one example per message and are loaded by the Python and the QML tests. A file has `wave` (the wave that implements the message), and either `request` and `reply`, or `push`. A request file can also have `pushes`, a list of messages the helper writes right before that reply. `range.json`, `accounts.json` and `calendars.json` are exactly what the helper answers for `tests/sample_month.py`.

- A **request** has `id`, a whole number the window chooses, and `request`, its name. The other fields are listed below. All listed fields are required; "or null" means the field is present and null.
- Each request gets exactly one **reply** with `reply` (the `id`) and `ok`. Replies can arrive in another order than the requests. Send a request that depends on another one after that one's reply.
- A **push** has `event` and no `reply`. It can arrive at any time, also between a request and its reply.
- A line that is not a valid request gets a reply too. `reply` is null when no usable `id` was found.

## Values

| Value | Form |
| --- | --- |
| Date | `"2026-03-10"` |
| Time | `"09:30"`, 24 hours |
| Local moment | `"2026-03-09T08:30"`, already in the local zone, without an offset |
| `key` of an event, `calendar`, `account` | Opaque text. Compare it, but do not take it apart. |
| `operation_id` | 32 characters from `0-9a-f`, a UUID without dashes, made by the window |
| `color` | `"#0b8043"`, the color of the account. White text is readable on it. |

The helper converts every zone. Dates and times in all messages are local wall time.

## Errors

A failed request answers `{"reply", "ok": false, "code", "message"}`. `message` is a sentence that can be shown to the user. Only `invalid` has one more field, `field`: the name of the editor field, or null.

| Code | Meaning | Wave |
| --- | --- | --- |
| `bad_request` | Not JSON, a field is missing or has the wrong type, or the `scope` is not the one of the open edit | 1 |
| `unknown_request` | The helper does not know this `request` | 1 |
| `invalid` | A date, time or text cannot be used; see `field` | 1 |
| `not_found` | The calendar, account or conflict no longer exists, or the event was deleted or moved out of the months the helper reads | 1 |
| `busy` | An edit is being sent, another process is reading the accounts, or the calendar of an opened event was not read again yet; try again in a moment | 1 |
| `settings_changed` | The settings file changed since it was read; ask for `settings` again | 1 |
| `database` | The database cannot be used, for example because a newer version wrote it | 1 |
| `internal` | An unexpected error | 1 |
| `bad_link` | The event has no link that may be opened | 2a |
| `view_only` | The event, its notes or its calendar cannot be changed | 3 |
| `account_inactive` | The account of the calendar is switched off, signed out or removed, or the calendar of an opened event is no longer available | 3 |
| `conflict_open` | The user has to choose a version of this event first | 3 |
| `pending_delete` | The event is waiting to be deleted; discard that first | 3 |
| `series_busy` | A whole-series edit and any other open edit of that series exclude each other. Two different single dates can both have an open edit. | 3 |
| `series_view_only` | This series cannot be edited as a whole | 3 |
| `repeat_fixed` | The repeat rule of an existing event cannot be changed | 3 |
| `offline` | The series could not be read from the provider. `message` says why, for example no connection or a missing sign-in. | 3 |
| `changed_again` | What the window showed is out of date, and the request was not stored. For a conflict or an event, the next `range` or `accounts` reply has the new version. For a whole series, send `load_series` again. For the draft of a new event that was sent in the meantime, open the event from the next `range` reply; a new series is then shown as its dates. | 3 |
| `missing_program` | A program is not installed; `message` names the package | 2a (`open_link`), 4 (`open_accounts`) |

## Event

`range` replies, `accounts` replies and `load_series` use the same object. Every field is always present.

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | text | Identifies the event in requests. A new event's key is its operation ID. After it was sent the event has another key, and requests accept both. |
| `calendar` | text or null | Null when the calendar or its account was removed and only the edit is left |
| `account` | text | The account the event belongs to |
| `color` | text | The account's color |
| `version` | text | Opaque. Send it back inside `seen`. Empty for a new event that was not sent yet. |
| `title`, `location`, `notes` | text | Plain text from a remote source, possibly empty. Never render it as rich text. |
| `all_day` | true or false | |
| `start_date` | date | First day |
| `start_time` | time or null | Null exactly when `all_day` is true |
| `end_date` | date | All-day: the last day, inclusive. Timed: the day of the end. |
| `end_time` | time or null | Null exactly when `all_day` is true. `"00:00"` means the event ends when `end_date` begins, so it is not drawn on that day. |
| `repeat` | object or null | `{"every": "day" / "week" / "month" / "year", "until": date or null}`. `until` is the last day, inclusive. Only for a new repeating event that was not sent yet, which is shown on its first date only. |
| `reminders` | list or null | Minutes before the start, sorted; an empty list means none. A negative number means that many minutes after the start of the first day or the event. Null means the calendar's default and appears only on an event whose open edit wants that. |
| `series` | true or false | The event is one date of a series, or a new repeating event |
| `notes_formatted` | true or false | The provider's notes may contain formatting, which saving changed notes removes. Google's notes show it. Microsoft sends text without saying, so it is true for all its notes. |
| `guests` | number | Number of invited people. If it is above 0 on an editable event, they are notified of a save or delete. For a Google event, saving nothing but other `reminders` does not notify them. |
| `organizer` | text or null | Name of the organizer when that is someone else |
| `link` | true or false | Whether `open_link` can open the event in the browser |
| `view_only` | object or null | `{"code", "message"}` when the event cannot be changed or deleted |
| `notes_view_only` | object or null | The same for the notes alone |
| `edit` | object or null | The open edit; see below. Null means everything shown is confirmed by the provider. |

Reasons for `view_only`: `read_only_calendar`, `other_organizer`, `special_type`, `locked`, `unknown_rule`. The reason for `notes_view_only` is `online_meeting`.

An event with an end earlier than its start on the same day is possible on the night clocks go back. `layout.js` handles it.

### Open edits

An event with an edit already shows the wanted values. A whole-series edit appears on every date of that series, with the same `operation_id`.

| Field | Type | Meaning |
| --- | --- | --- |
| `operation_id` | text | Identifies the edit in `resolve_conflict`, `discard_edit` and `send_edits` |
| `operation` | text | `create`, `update` or `delete`. A `delete` is still shown until the provider confirms it. |
| `scope` | text | `event` or `series` |
| `state` | text | `waiting`, `sending`, `held`, `failed` or `conflict` |
| `code`, `message` | text or null | Why the edit is `failed`, or why it is still `waiting`. `series_busy` can come with any state except `sending`. Both null or both set. |
| `changed` | list | For an update: which of `title`, `location`, `notes`, `reminders`, `times` the user changed. Otherwise empty. |
| `choices` | list | Only for `conflict`: which `choice` values `resolve_conflict` accepts. Every edit can also be discarded. |
| `theirs` | object or null | Only for `conflict`: the version found at the provider, with `version`, `guests`, `title`, `location`, `notes`, `all_day`, `start_date`, `start_time`, `end_date`, `end_time`, `reminders`. Null in a conflict means the event was deleted elsewhere, or that a series took its place. When `guests` is above 0, `keep_mine` and `delete_anyway` notify them, with the same exception for nothing but other `reminders`. |
| `calendar_name`, `account_label` | text | Names to show even after the calendar or account was removed |

- `waiting` is sent on its own when the account is active and online. A new event that was deleted while its request had no answer also stays `waiting`, until it was found and deleted, or was not found ten minutes after the request.
- `held` belongs to an account that was removed and added again. It is sent only after `send_edits`. Saving it again or resolving its conflict does not release it.
- `failed` was refused, or its result is unclear. It is sent again only after `send_edits` or another save. A new Microsoft event with the code `unclear` may exist already, so only `send_edits` lets it be sent once more, after another look. With the code `series_busy` it stays `failed` until the other edit of the series was sent or discarded.
- `conflict` needs `resolve_conflict` or `discard_edit`. `choices` is `["keep_mine", "keep_theirs"]` for an update, `["delete_anyway", "keep_theirs"]` for a delete, `["create_again"]` when an event was deleted elsewhere or replaced by a series, and empty when a whole series was.

Edit codes: `refused`, `no_access`, `unclear`, `offline`, `provider_error`, `series_busy`.

## Requests

### `hello` (wave 1)

No fields. Reply: `version`, `zone` (the local zone name, for display), and the fields of `settings`.

### `settings` (wave 1)

No fields. Reply:

- `settings`: `default_calendar` (text or null), `first_weekday` (`"monday"` or `"sunday"`), `background_sync` and `reminders` (true or false).
- `revision`: opaque text for `save_settings`.
- `problem`: null, or `{"code": "settings_broken", "message"}` when the file cannot be used. `settings` then holds the defaults, and saving replaces the file.
- `installed`: whether the calendar is installed for this user. Without that, `background_sync` and `reminders` are stored but nothing runs while the window is closed.

### `save_settings` (wave 1)

Fields: `settings`, complete as above, and `revision` from the last reply. Reply: the same fields as `settings`, with the new `revision`. Fails with `settings_changed` when the file changed. A changed `background_sync` also switches the timer of the installed calendar. When that fails, the setting is saved all the same and `problem` has the code `timer_failed`.

### `accounts` (wave 1)

No fields. Asks GNOME Online Accounts and stores the answer. Send the next one only after the reply. Reply:

- `goa_problem`: null, or `{"code", "message"}` with the code `goa_unavailable`. The accounts are then the ones known before.
- `accounts`: a list of
  - `account`, `label`, `color`
  - `provider`: `google`, `ms_graph`, `owncloud` (Nextcloud) or `webdav` (any other CalDAV server)
  - `state`: `active`, `off` (switched off here), `off_in_goa` (calendar switched off in GNOME Online Accounts) or `removed`. A removed account is listed only while it has open edits.
  - `attention`: true when the account needs a new sign-in
  - `synced_at`: local moment of the last complete sync, or null
  - `problem`: null, or `{"code", "message"}` from the last sync with one of the codes `sign_in_needed`, `offline`, `no_access`, `provider_error`, `incomplete`, `no_certificates`, `insecure`
  - `edits`: every open edit of this account as a complete event with `edit` set, oldest first, whatever its date. Events of hidden calendars are included.

### `calendars` (wave 1)

No fields. Reply:

- `default_calendar`: the calendar for new events, or null when none is writable. It is the one from the settings while that is usable, otherwise a main calendar.
- `calendars`: a list of `calendar`, `account`, `name`, `color` (the account's), `writable` and `visible`. Calendars of switched-off accounts are listed, those of removed accounts are not.

### `range` (wave 1)

Fields: `start` and `end`, dates with `end` exclusive and at most 370 days apart, and `generation`, a whole number that the reply repeats. Drop a reply whose `generation` is not the latest. Reply:

- `generation`, `start`, `end`
- `coverage`: `complete` is false when some of these days were never read for a shown calendar, not in the last two minutes, or need to be read again. Show days as possibly out of date only when `loading` is false too. The stored events are in the reply either way, so keep showing them. `loading` is true while the helper reads some of them, which it starts by itself for days that are not complete. `changed` follows, also when the read failed; `loading` is then false for two minutes or until `sync`. `read_at` is the local moment of the oldest read, or null.
- `events`: every event that touches one of the days, once, however many days it spans. Its dates can lie outside the range. The order is by `start_date`, all-day events first, then `start_time`, then longer events first, by their real length.
- `same`: a list of groups of keys from `events`. The events of a group have the same title and times in different calendars, so show only the first of each group. It can be changed if any of them can. Titles are compared without letter case and extra spaces. Events without a title or with an open edit are in no group.

Events of hidden calendars are left out.

### `event` (wave 4)

Fields: `key`, and `calendar` of the event as last seen. Reply: `event`, the complete event object as in `range`, whatever its date and also when its calendar is hidden. The operation ID of a new event finds the event that came out of it. For a series that is its first stored date. Right after a new series was sent its dates are not stored yet, so the reply is `not_found` until they were read. `account_inactive` means that the account or calendar is not available, which says nothing about the event.

### `set_calendar_visible` (wave 1)

Fields: `calendar`, `visible`. The reply has no more fields.

### `set_account_enabled` (wave 1)

Fields: `account`, `enabled`. Switching off removes the stored events and keeps open edits. Waits for a running send and fails with `busy` after 15 seconds. The reply has no more fields.

### `sync` (wave 2a)

No fields. Sends the waiting edits and then reads. Reply: `started`, false when another read is already running. Progress arrives as `status` and `changed`.

### `open_link` (wave 2a)

Field: `key`. Opens the event in the browser. The reply has no more fields.

### `save_event` (wave 3)

| Field | Type | Meaning |
| --- | --- | --- |
| `operation_id` | text | Made when the editor opens. Repeat the same one when a reply was lost; the edit is stored once. |
| `key` | text or null | Null for a new event |
| `scope` | text | `event`, or `series` after `load_series` |
| `calendar` | text or null | For a new event: its calendar. Otherwise null. |
| `fields` | object | The editor's content: `title`, `location`, `notes`, `all_day`, `start_date`, `start_time`, `end_date`, `end_time`, `repeat`, `reminders`, all in the form used by the event object |
| `seen` | object or null | The complete event object the editor was opened with, unchanged. For `scope` `series` it is the `series` object from `load_series`. Null for a new event. `seen` is only sent, never part of a reply. The helper compares `fields` with it, so an edit never undoes a change that arrived while the editor was open. |

Changed `reminders` are refused with `invalid` and the field `reminders` when the provider of the calendar cannot store them. Values the user left alone are never checked.

- Each value is a whole number from 0 to 40320, which is four weeks.
- `google` takes up to five values, and null, which also replaces the event's own e-mail reminders by the calendar's.
- `ms_graph` takes one value at most, and null only for a new event. An existing event cannot go back to the calendar's default.
- `owncloud` and `webdav` take up to five values. They have no default, so null means none for a new event and is refused for an existing one.

Reply: `key`. The edit is stored when the reply arrives; sending follows by itself, and its result arrives as `changed`. With `scope` `series`, `start_date`, `end_date`, `all_day` and `repeat` must stay as they were.

When the event has an open edit, `scope` has to be the `scope` in its `edit`. Any other one is refused with `bad_request`, so that a request for one date never changes the edit of the whole series. An open edit with the `scope` `series` is saved or deleted with the event object from `accounts` as `seen`, without `load_series` and without a connection. A new repeating event has the `scope` `event` until the provider confirmed it; if that happened while the editor was open, the reply is `changed_again`.

`not_found` means the event was deleted elsewhere while the editor was open, or moved to a date outside the months the helper reads. The helper cannot tell these apart, so say both. The draft can be saved as a new event with `key` null and a new `operation_id`, but only when the user was told that this makes a new event, because the moved one still exists. Other reasons for an event that is not stored have their own code: `account_inactive` means its account or calendar is not available, and `busy` that the account was switched on again but the days of the event were not read yet. Keep the draft in both cases.

### `delete_event` (wave 3)

Fields: `operation_id`, `key`, `scope` and `seen` as above, with the same refusals. Reply: `key`. A new event that was never sent is gone at once.

### `load_series` (wave 3)

Field: `key` of one date of the series, or of the series itself while one of its dates is known. Reads the series from the provider. Reply: `series`, the series itself and not the clicked date, as an event object with the series' own `key`, `version`, first date and times, `repeat` null and `edit` null. Use it for the editor and as `seen`.

### `resolve_conflict` (wave 3)

Fields: `operation_id`, `choice`, `shown_version` (`theirs.version`, or null when `theirs` was null), and `new_operation_id`, a new operation ID for `create_again`, otherwise null. Fails with `view_only` when the version found cannot be changed, or not its notes and the edit writes them; `keep_theirs` and `discard_edit` still work. The reply has no more fields.

### `discard_edit` (wave 3)

Field: `operation_id`. The event returns to what the provider has. Fails with `busy` while an edit is being sent. The reply has no more fields.

### `send_edits` (wave 3)

Field: `operation_ids`, a list of held or failed edits to send now. An empty list only sends what is waiting. The reply arrives before the result. The reply has no more fields.

### `open_accounts` (wave 4)

No fields. Opens the window of GNOME Online Accounts, or GNOME Settings when only that is installed. Fails with `missing_program` when both are missing. The reply has no more fields.

### `install` (wave 4)

No fields. Installs the running program for this user, or updates it, as the option `--install` does: the program, the command, the menu entry, the sync timer and the reminder service. Reply: the same fields as `settings`. When the program is installed but its background work did not start, `problem` has the code `background_off`. Fails with `install_failed` when a file belongs to something else or cannot be written. The reply can take some seconds.

## Pushes

### `changed` (wave 1)

`what`: a list with one or more of `events`, `calendars`, `accounts`, `settings`. Ask again for what is on screen: `range` for `events`, and the request of the same name for the others. The helper also pushes it for changes the window asked for itself, before that request's reply. From wave 2a on it also reports changes made by the background sync.

### `status` (wave 2a)

Sent after `hello` and whenever a value changes.

| Field | Type | Meaning |
| --- | --- | --- |
| `syncing` | true or false | Reading or sending right now |
| `offline` | true or false | The last attempt found no connection for any account. Any answer of a provider, also a refusal, proves a connection. An account whose sign-in GNOME Online Accounts reports as expired says nothing about it. |
| `synced_at` | local moment or null | End of the last complete sync. With several accounts the oldest one, without those that need a new sign-in. |
| `waiting` | number | Edits in the states `waiting` and `sending` |
| `held`, `failed`, `conflicts` | number | Edits in these states |
| `sign_in` | list | The `account` of each active account that needs a new sign-in |
