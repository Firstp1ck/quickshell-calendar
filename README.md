# Quickshell Calendar

<img src="quickshell/calendar/icon.svg" alt="Quickshell Calendar icon" width="72" />

See and edit the appointments of several Google and Microsoft accounts in one
window, also without a connection. Open it on its own, or add it to a Hyprland
desktop, where the Waybar clock shows your next events when you hover over it.

You sign in through GNOME Online Accounts, so the calendar never sees your
password. The AppImage includes Quickshell, Qt, Python and the interface font.

**[Quick start](#quick-start)** · [Use](#use) · [Desktop](#add-it-to-the-desktop) · [Limits](#what-it-cannot-do) · [Privacy](#privacy) · [User reference](TECHNICAL.md) · [Development](DEVELOPMENT.md)

![Month view with the events of three accounts, each in its own color](docs/images/month.png)

All pictures show made-up events, drawn by the real views. They show the calendar without
a connection, so the last line lists changes that were not sent yet.

## Quick start

You need x86-64 Linux with glibc 2.39 or newer, a graphical Wayland session with
OpenGL drivers, and systemd. The calendar is developed on Arch Linux with Hyprland.
Other distributions and desktops are untested.

### 1. Install the requirements

On Arch Linux:

```sh
sudo pacman -S --needed gnome-online-accounts-gtk gnome-keyring libnotify xdg-utils ca-certificates
```

- `gnome-online-accounts-gtk` is the window where you sign in. It also installs
  GNOME Online Accounts, which keeps the sign-in. GNOME Settings works too.
- `gnome-keyring` stores the sign-in. Skip it if another program already provides
  the Secret Service, for example KeePassXC.
- `libnotify` shows the reminders. You also need a notification service, such as
  `mako`, `dunst` or `swaync`. Most desktops already run one.
- `xdg-utils` opens an event in the browser.

### 2. Download and install the calendar

Download `Quickshell_Calendar-0.1.0-x86_64.tar` and its `.sha256` file from
[GitHub Releases](https://github.com/Firstp1ck/quickshell-calendar/releases).
The archive holds the AppImage, the sources of the bundled software and their
checksums. Then run in the download folder:

```sh
sha256sum -c Quickshell_Calendar-0.1.0-x86_64.tar.sha256
tar -xf Quickshell_Calendar-0.1.0-x86_64.tar
chmod +x Quickshell_Calendar-0.1.0-x86_64.AppImage
./Quickshell_Calendar-0.1.0-x86_64.AppImage --install
```

This installs the calendar for your user, without `sudo`. You get the command
`~/.local/bin/quickshell-calendar`, a menu entry, a timer that syncs every 15
minutes and a service that shows reminders. You can delete the download afterwards.

To look at the calendar first, run the AppImage without `--install`. Background
sync and reminders need the installation. If the AppImage cannot start because FUSE
is missing, add `--appimage-extract-and-run` as the first option.

### 3. Add your accounts

![Welcome page with the button Add account](docs/images/welcome.png)

1. Open **Quickshell Calendar** from the application menu.
2. Choose **Add account**. The window of GNOME Online Accounts opens.
3. Choose **Google** or **Microsoft 365** there, sign in and leave **Calendar**
   switched on.
4. Return to the calendar. The account appears within a few seconds. Repeat this
   for every account, then choose **Continue**.

The first sync reads the previous month and the next six months. Other months are
read when you open them. Everything that was read stays available offline.

## Use

- Click an event to see its details, then choose **Edit** or **Delete**.
- Click a day in the month to select it, then press `N` or choose **+** to add an
  event. In the week and the day, click a free time.
- Choose the gear to add accounts, hide calendars, pick the calendar for new
  events, set the first day of the week, or switch background sync and reminders.

| Key | Action |
| --- | --- |
| `D`, `W`, `M` | Day, week or month |
| `T` | Today |
| Arrow keys | Move to another day or event |
| `Enter` | Open the selected day or event |
| `N` | New event |
| `Ctrl+S` | Save |
| `Delete` | Delete the event, after a question |
| `Escape` | One step back, then hide or close the window |

![Week view with overlapping events](docs/images/week.png)

![Day view with all-day events on top](docs/images/day.png)

### Edit events

![Details of an event](docs/images/event.png)

![Editor for a new repeating event](docs/images/editor.png)

An event can repeat daily, weekly, monthly or yearly. When you change or delete a
repeating event, the calendar asks whether you mean this date or the whole series.

Without a connection, your change is stored, marked as waiting and sent later. If
the event was changed somewhere else in the meantime, nothing is overwritten. You
see both versions and pick one. See
[how changes are sent](TECHNICAL.md#changes-and-conflicts).

### Reminders

The editor sets the reminder of each event. **Calendar default** uses the
reminders of your Google calendar or Outlook. An installed calendar shows reminders
also while the window is closed. The same event in several calendars reminds once.

![Accounts, their calendars and the settings](docs/images/accounts.png)

## Add it to the desktop

The samples in this repository connect the installed calendar to Waybar, Pyprland
and Hyprland with Lua configuration. Merge them into your own files.
Installing the calendar never changes these files.
<!-- check in wave 6: the three samples on a real desktop -->

![Waybar tooltip with a timeline of the next events](docs/images/hover-timeline.png)

1. Install the programs. Pyprland comes from the AUR, here with `yay`:

   ```sh
   sudo pacman -S --needed waybar ttf-jetbrains-mono-nerd
   yay -S pyprland
   ```

2. **Pyprland** shows and hides the window. Add `[scratchpads.calendar]` from
   [pypr/config.toml](pypr/config.toml) to `~/.config/pypr/config.toml`, and
   `"scratchpads"` to your list of plugins. `pypr` must be started with Hyprland.
3. **Hyprland** lets the windows float. Add the rules from
   [hypr/calendar.lua](hypr/calendar.lua) to your Lua configuration.
4. **Waybar** shows the date and time. Add `custom/calendar` from
   [waybar/config.jsonc](waybar/config.jsonc) to your configuration, and put it in
   the module list in place of `clock`. Copy the style and the menu, and add
   `@import "calendar.css";` at the top of your `style.css`:

   ```sh
   mkdir -p ~/.config/waybar
   cp -n waybar/calendar.css waybar/calendar_menu.xml ~/.config/waybar/
   ```

5. Restart Pyprland and Waybar, and reload Hyprland.

Hover over the clock to see your next events, up to 16. Click it to show or
hide the calendar, and right-click it for the menu. The Timer entries in the menu
are examples that you can remove. See [the user reference](TECHNICAL.md#desktop-integration)
for details.

## What it cannot do

- Invitations from other people are view-only. You cannot answer them or invite
  guests. **Open in browser** takes you to the event.
- The repeat rule of an existing series cannot be changed. You can change its time
  and texts, or delete it.
- Microsoft events have one reminder at most.
- Only Google and Microsoft 365 accounts from GNOME Online Accounts work. If your
  organization does not allow that sign-in, its calendar cannot be added.

## Privacy

- The calendar talks only to Google Calendar (`www.googleapis.com`) and Microsoft
  Graph (`graph.microsoft.com`), and only for the accounts you added. There is no
  other server and no usage tracking.
- Your sign-in stays in GNOME Online Accounts. The calendar asks for a short-lived
  access token, keeps it in memory and never stores it.
- Your events are stored unencrypted in `~/.local/share/quickshell-calendar`, in a
  folder that only your user can open.
- A reminder passes the title, time and place to `notify-send` as arguments. Other
  programs of your user can read them while the notification is being sent, and
  your notification service may keep a history.

[Privacy in detail](TECHNICAL.md#privacy) lists every file.

## Remove it

Close the calendar first. A scratchpad keeps running when it is hidden, so show it and
close it with your Hyprland key for closing windows. <!-- check in wave 6 --> Then run:

```sh
~/.local/bin/quickshell-calendar --uninstall --purge-data
```

This removes the program, the timer, the reminder service and the stored events. It
stops when changes were not sent yet and tells you how many. Leave out
`--purge-data` to keep the stored events. Your accounts stay in GNOME Online
Accounts until you remove them there. See [updates and removal](TECHNICAL.md#updates-and-removal).

## Help

The [user reference](TECHNICAL.md) covers settings, storage and
[troubleshooting](TECHNICAL.md#troubleshooting).
[Report a bug](https://github.com/Firstp1ck/quickshell-calendar/issues) with the
steps that reproduce it and the output of `quickshell-calendar --diagnose`, which
contains no names, addresses or titles.

## License

Quickshell Calendar is [MIT licensed](LICENSE). The bundled software, the font and
the time zone names keep their own licenses. See the
[third-party notices](packaging/THIRD_PARTY.md).
