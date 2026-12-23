# Quickshell Calendar user reference

[First use](README.md#quick-start) · [Contributor guide](DEVELOPMENT.md)

## Requirements

| Need | Arch package | Used for |
| --- | --- | --- |
| GNOME Online Accounts and its window | `gnome-online-accounts-gtk`, or `gnome-control-center` | Sign-in and access tokens |
| A Secret Service | `gnome-keyring` or another provider | GNOME Online Accounts keeps the sign-in there |
| systemd user session | `systemd` | `busctl` for the accounts, `systemctl` for background sync and reminders |
| `notify-send` and a notification service | `libnotify`, and for example `mako` | Reminders |
| Certificates | `ca-certificates` | Encrypted connections |
| `xdg-open` | `xdg-utils` | **Open in browser** |
| Waybar, Pyprland, Hyprland | `waybar`, `hyprland`, `pyprland` from the AUR | Optional desktop integration |
| JetBrainsMono Nerd Font | `ttf-jetbrains-mono-nerd` | Waybar tooltip and the source installation |

The x86-64 AppImage bundles Quickshell 0.3.2 with Qt 6.8.3, Python 3.12 and the
interface font. It needs glibc 2.39 or newer. The host supplies the OpenGL and EGL
libraries and the graphics drivers. On Ubuntu 24.04 these are `libgl1`, `libegl1`,
`libopengl0`, `libdrm2` and `libgbm1`. The programs in the table always come from the
host. Only Arch Linux with Hyprland is used for development. Other distributions and
desktops are untested.

### Install from source

Install Quickshell 0.3.2, Python 3.11 or newer and the font, together with the programs above:

```sh
sudo pacman -S --needed quickshell python ttf-jetbrains-mono-nerd
git clone https://github.com/Firstp1ck/quickshell-calendar.git
cd quickshell-calendar
python3 quickshell/calendar/launcher.py --install
```

The installation copies the program, so the checkout is not needed afterwards. Run
the last command from an updated checkout to update it. Without `--install`, the same
command opens the window.

## Command line

`~/.local/bin/quickshell-calendar` takes one of these options. The AppImage and
`launcher.py` take the same ones.

| Option | Effect |
| --- | --- |
| none | Opens the window |
| `--scratchpad` | Opens the window for the Pyprland scratchpad |
| `--sync` | Sends waiting changes and reads all accounts once |
| `--waybar` | Writes the lines for a Waybar module |
| `--reminders` | Shows reminders until it is ended |
| `--diagnose` | Checks programs, accounts and stored data. Shows no names, addresses or titles |
| `--install` | Installs or updates the program for your user. **Install** in the window does the same |
| `--uninstall` | Removes the program. Settings and stored calendars stay |
| `--uninstall --purge-data` | Also deletes the stored calendars, but not while changes are waiting |
| `--uninstall --purge-data --force` | Also deletes changes that were not sent |
| `--version` | Shows the version |

## Accounts

**Add account** opens the window of GNOME Online Accounts. You can add any number of
accounts. Each one gets its own color. These types work:

| Type in GNOME Online Accounts | For |
| --- | --- |
| **Google** | Google Calendar |
| **Microsoft 365** | Outlook.com and Microsoft 365 |
| **Nextcloud** | Nextcloud. With two-factor sign-in, make an app password in Nextcloud first |
| **Calendar, Contacts and Files** | Any other CalDAV server, such as Radicale. Many mail providers want an app password |

Other types there, such as Microsoft Exchange, are not shown in the calendar.

CalDAV was tested with Nextcloud 35 and Radicale. For these accounts:

- The server needs `https` with a valid certificate, also if you accepted another one in
  GNOME Online Accounts. Without it the account shows "The connection to this server is
  not secure". Plain `http` works only for a server on this computer.
- The server has to accept the password with Basic authentication. Digest does not work.
- The calendar works out repeating events itself. An event with a rule that it does not
  know, such as every hour or more than 24 times a day, is view-only and shows only its
  first date. A series is also view-only when one change counts for all later dates, or
  when extra dates have their own length.
- There is no **Calendar default** for reminders, and no **Open in browser**.

- Switch an account off in the calendar to stop reading it. Its stored events are
  deleted from this computer. The provider keeps them, and switching the account on
  reads them again.
- Untick a calendar to hide its events. They then also disappear from the Waybar
  tooltip and give no reminders.
- An event with the same title and time in several calendars, such as a public holiday,
  is shown once with the colors of all its accounts. Open it to see the other calendars
  under **Also in**. Editing or deleting it changes only the calendar that is open.
  An event with an open change is always shown on its own.
- **Sign in again** appears when the provider refused the stored sign-in. It opens
  the window of GNOME Online Accounts.
- When you remove an account in GNOME Online Accounts, its stored events are deleted
  here. Changes that were not sent stay in the list **Not sent**. If you add the same
  account again, **Send** sends them.

## Sync and offline use

An installed calendar syncs every 15 minutes through the systemd timer
`quickshell-calendar-sync.timer`. While the window is active,
it syncs every five minutes, and when you return to it after more than two minutes.

A sync covers the previous month to six months ahead. Other months are read when you
open them and are then also available offline. The line below the calendar says when
you are offline and how old the shown events are.

The setting **Sync in the background while the window is closed** switches the timer
on and off.

## Changes and conflicts

A saved change is stored on this computer first and then sent. The calendar never
changes anything at a provider unless you saved or deleted an event.

- **Waiting** changes are sent as soon as there is a connection.
- **Conflict:** the event was changed somewhere else since you saw it. Open the event
  to compare both versions. **Keep mine** applies only the fields you changed.
  **Keep theirs** drops your change. If the event was deleted elsewhere, choose
  between **Create again** and **Discard**.
- **Not sent:** the provider refused the change, or it is unclear whether it arrived.
  The accounts page lists these changes with **Send** and **Discard**.

Know these limits before you edit:

- Microsoft does not check the version of an event when it is deleted. The calendar
  compares the event right before that. A change that someone makes in the moment
  between the two requests is deleted with the event.
- With Google and Microsoft, changing the time of a whole series brings back single
  dates that you changed or deleted. With CalDAV they stay. With Google, a new title for the series also replaces titles that you
  changed on single dates. The editor warns you before you save.
- Changing a whole series needs a connection. Its start cannot move to another day.
- If an event has guests, the provider notifies them when you change or delete it.
  The calendar says so first.
- Notes with formatting lose it when you change the notes. Notes that hold the details
  of an online meeting are view-only.
- A new Microsoft event with a lost answer is searched for only around its start. If it
  was moved more than two days by then, it is not found, and the calendar asks you what to do.

## Reminders

The service `quickshell-calendar-reminders.service` checks for reminders each full
minute and shows them with `notify-send`. It reads only the
stored events, so a reminder that you change on your phone counts after the next sync.

- After sleep or a late start, a missed reminder still appears if the event has not
  started, or started less than 15 minutes ago.
- The same event in several calendars reminds once. Reminders set to different times
  still appear at each time.
- **Calendar default** on a new event gives no reminder until the event was sent,
  because the provider decides it.
- Google's e-mail reminders are sent by Google and are not shown here. They stay when
  you change other reminders.
- Microsoft knows one reminder per event. An existing Microsoft event cannot go back
  to **Calendar default**.

**Show reminders** in the settings switches all of them off. Your phone or browser may
show the same reminder too.

## Desktop integration

[Add it to the desktop](README.md#add-it-to-the-desktop) has the steps. The samples in this
repository are the setup with Waybar, Pyprland and Hyprland together. Merge them into your
existing files. Copying a complete sample over your configuration would replace unrelated
settings.

### Waybar

[waybar/config.jsonc](waybar/config.jsonc) replaces the `clock` module with
`custom/calendar`. The text has the same form as `Wed 23 Dec 2026 | 14:05`, in the
language of your system. The tooltip shows the next 16 events
within 31 days. Each bar has the color of the account. An event that several
calendars have is one bar, with the colors of the other accounts at its end.

- A left click runs `pypr toggle calendar`. Without Pyprland, `on-click` is
  `$HOME/.local/bin/quickshell-calendar`, which opens a new window on every click.
- A right click opens the menu from [waybar/calendar_menu.xml](waybar/calendar_menu.xml).
  **Timer** starts a 10 minute timer and **Timestop** stops it. They are examples and
  have nothing to do with your events. To remove one, delete its entry from the menu
  file and from `menu-actions`.
- [waybar/calendar.css](waybar/calendar.css) styles the module and all Waybar tooltips.
  Remove the `tooltip` rules to keep your own.

### Pyprland and Hyprland

[pypr/config.toml](pypr/config.toml) defines the scratchpad `calendar`. `Escape` and a
click outside the window hide it. The window keeps running, and a draft you started is
still there when you show it again.

[hypr/calendar.lua](hypr/calendar.lua) makes both windows float. The scratchpad has the
class `quickshell.calendar`, and the standalone window has `quickshell.calendar.window`.
A key that toggles the scratchpad runs `pypr toggle calendar`.

## Settings and storage

Your paths differ if you set `XDG_CONFIG_HOME` or `XDG_DATA_HOME`.

| Location | Contents |
| --- | --- |
| `~/.config/quickshell-calendar/config.toml` | Settings: default calendar, first weekday, background sync, reminders |
| `~/.local/share/quickshell-calendar/calendar.sqlite3` | Accounts, calendars, events and changes that were not sent |
| `~/.local/share/quickshell-calendar/app` | The installed program |
| `~/.local/bin/quickshell-calendar` | The command |
| `~/.local/share/applications/quickshell-calendar.desktop` | Menu entry |
| `~/.local/share/icons/hicolor/scalable/apps/quickshell-calendar.svg` | Icon |
| `~/.config/systemd/user/quickshell-calendar-*` | Sync service, sync timer and reminder service |

`XDG_CONFIG_HOME` must also be known to your systemd user session. If only your shell
sets it, systemd does not find the units, and the installation says so.

You can edit the settings file. If it has a mistake, the calendar uses the default
settings, says so and leaves the file alone until you change a setting in the window.

## Privacy

- **Services:** requests go to `www.googleapis.com`, `graph.microsoft.com` and the CalDAV
  servers of your accounts, only for accounts that are switched on. GNOME Online Accounts does the sign-in on its own
  and contacts the providers for that. A `https_proxy` set in your environment is used,
  a `http_proxy` is not.
- **Sign-in:** GNOME Online Accounts keeps the sign-in in your keyring. The calendar gets
  an access token for each sync, or the password of a CalDAV account. It keeps them in
  memory and never writes them to a file, a log or a program argument. A password goes
  only to the server of its account, never to another one that the server points to. The
  one exception is iCloud, which uses several servers under `icloud.com`. It was not tested.
- **On disk:** the database holds account addresses, calendar names, and the titles,
  times, places, notes, organizer names, number of guests and reminders of your events.
  The addresses of guests are not stored. The folder has the mode 0700 and the database
  0600. The data is not encrypted, so back it up accordingly.
- **Reminders:** title, time and place go to `notify-send` as program arguments. Other
  programs of your user can read them in that moment, and your notification service may
  keep and show them, also on a lock screen.
- **Waybar:** the titles of the next events go to Waybar for the tooltip.
- **Logs:** messages in the system journal hold no titles, notes, addresses or tokens.
  `--diagnose` shows counts, states and versions only.

## Updates and removal

Close the calendar before an update. Run the newer AppImage with `--install`. It
replaces the program, restarts the timer and the reminder service, and keeps settings
and stored events. Restart Waybar afterwards, because it keeps running the old version.
An older version refuses a database that a newer one changed.

Close the calendar before you remove it. The scratchpad only hides with `Escape` and its
close button, so show it and close it with your Hyprland key for closing windows.
Also take the module out of Waybar.

```sh
~/.local/bin/quickshell-calendar --uninstall
```

removes the program, the command, the menu entry, the icon and the systemd units.
Settings and stored events stay, and it says how many changes were not sent. With
`--purge-data` the stored events are deleted too. That stops without removing anything
while the window is open or changes are waiting.

The settings file always stays. Delete `~/.config/quickshell-calendar` yourself, as well
as the parts you added to Waybar, Pyprland and Hyprland. Your accounts stay in GNOME
Online Accounts until you remove them there. Google and Microsoft also list the access
of GNOME in the security settings of your account.

## Troubleshooting

Start with this command. It changes nothing:

```sh
~/.local/bin/quickshell-calendar --diagnose
```

- **"GNOME Online Accounts is not available":** install the package from the table and
  log in again. `programs` in the output shows what is missing.
- **No account after signing in:** check that **Calendar** is switched on for it in
  GNOME Online Accounts, and that its type is in the table under [Accounts](#accounts).
- **"The connection to this server is not secure":** the CalDAV server has no `https`, or
  its certificate has expired, is self-signed or belongs to another name.
- **The sign-in is lost after a restart:** no Secret Service is running, or your keyring
  is locked.
- **No reminders:** `notifications` in the output says whether a notification service
  answers. `reminder_service` must be `active`. Its messages are in
  `journalctl --user -u quickshell-calendar-reminders.service`.
- **Events are old:** look at `sync_timer` and at `synced_at` and `problem` of the
  account. `quickshell-calendar --sync` syncs at once.
- **"No certificate bundle was found":** install `ca-certificates`.
- **The AppImage does not start because of FUSE:** add `--appimage-extract-and-run` as
  the first option. The installed calendar does not need FUSE.
- **"This file belongs to something else and is not replaced":** the installation found
  a file it did not write. Look at it and move it away, then install again.
