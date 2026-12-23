# Quickshell Calendar

<img src="quickshell/calendar/icon.svg" alt="Quickshell Calendar icon" width="72" />

See and edit the appointments of several Google, Microsoft, Nextcloud and other CalDAV
accounts in one window, also without a connection. Open it on its own, or add it to a Hyprland
desktop, where the Waybar clock shows your next events when you hover over it.

You sign in through GNOME Online Accounts, and the calendar never stores a password or
token. The AppImage includes Quickshell, Qt, Python and the interface font.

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

### 2. Download and start the calendar

Download `Quickshell_Calendar-0.1.0-x86_64.tar` and its `.sha256` file from
[GitHub Releases](https://github.com/Firstp1ck/quickshell-calendar/releases).
The archive holds the AppImage, the sources of the bundled software and their
checksums. Then run in the download folder:

```sh
sha256sum -c Quickshell_Calendar-0.1.0-x86_64.tar.sha256
tar -xf Quickshell_Calendar-0.1.0-x86_64.tar
chmod +x Quickshell_Calendar-0.1.0-x86_64.AppImage
./Quickshell_Calendar-0.1.0-x86_64.AppImage
```

If it cannot start because FUSE is missing, add `--appimage-extract-and-run` as the
first option.

### 3. Add your accounts and install

![Welcome page with the button Add account](docs/images/welcome.png)

1. Choose **Add account**. The window of GNOME Online Accounts opens.
2. Choose **Google**, **Microsoft 365**, **Nextcloud** or, for any other CalDAV server,
   **Calendar, Contacts and Files**. Sign in and leave **Calendar** switched on.
3. Return to the calendar. The account appears within a few seconds. Repeat this
   for every account.
4. Choose **Install**, then **Continue**.

**Install** needs no `sudo`. It adds **Quickshell Calendar** to your application menu
and the command `~/.local/bin/quickshell-calendar`. It also starts a timer that syncs
every 15 minutes and a service that shows reminders. You can delete the download
afterwards.

If you skip it, the calendar works only while its window is open. The button is also in
the settings, and running the AppImage with `--install` in a terminal does the same.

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

[Install the calendar](#3-add-your-accounts-and-install) first. It never changes your
desktop configuration, so you add these parts yourself. Waybar works alone. Pyprland and
Hyprland are optional.

### Waybar

![Waybar tooltip with a timeline of the next events](docs/images/hover-timeline.png)

The module shows the date and time. Hover over it to see your next events, up to 16,
and click it to open the calendar.

1. Open your Waybar configuration, usually `~/.config/waybar/config.jsonc` or
   `~/.config/waybar/config`. Add this module next to the other modules, inside the
   outer braces:

   ```jsonc
   "custom/calendar": {
     "exec": "\"$HOME/.local/bin/quickshell-calendar\" --waybar",
     "return-type": "json",
     "restart-interval": 3,
     "exec-on-event": false,
     "on-click": "$HOME/.local/bin/quickshell-calendar"
   },
   ```

2. Put `"custom/calendar"` into `modules-left`, `modules-center` or `modules-right`. If
   you have `"clock"` there, replace it, because the module shows the time too:

   ```jsonc
   "modules-center": ["custom/calendar"],
   ```

3. For the look in the picture, save this as `~/.config/waybar/calendar.css`. It uses
   the font `ttf-jetbrains-mono-nerd`. The two `tooltip` rules change the tooltips of all
   modules, so leave them out to keep yours.

   ```css
   #custom-calendar {
     color: #96d8ff;
     background: rgba(21, 18, 27, 0.8);
     font-family: "JetBrainsMono Nerd Font";
     font-weight: bold;
     font-size: 15px;
     padding: 6px 10px;
     margin: 4px 0 0;
     border: 0.75px solid #96d8ff;
     border-radius: 10px;
   }

   #custom-calendar:hover {
     background-color: rgba(18, 38, 70, 0.5);
     border-color: #cdd6f4;
   }

   tooltip {
     background: #11111b;
     border: 1px solid #96d8ff;
     border-radius: 10px;
   }

   tooltip label {
     color: #cdd6f4;
   }
   ```

   Then add this line at the top of `~/.config/waybar/style.css`:

   ```css
   @import "calendar.css";
   ```

4. Reload Waybar:

   ```sh
   pkill -USR2 -x waybar
   ```

If the module stays empty, run `~/.local/bin/quickshell-calendar --waybar` in a terminal.
It should print a line that starts with `{"text":`. End it with `Ctrl+C`. If it prints
one, look for the mistake in the Waybar configuration.

<details>
<summary>Optional: a right-click menu with a 10 minute timer</summary>

Save this as `~/.config/waybar/calendar_menu.xml`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <object class="GtkMenu" id="menu">
    <child>
      <object class="GtkMenuItem" id="calendar">
        <property name="label">Calendar</property>
      </object>
    </child>
    <child><object class="GtkSeparatorMenuItem"/></child>
    <child>
      <object class="GtkMenuItem" id="timer">
        <property name="label">Timer</property>
      </object>
    </child>
    <child>
      <object class="GtkMenuItem" id="timestop">
        <property name="label">Timestop</property>
      </object>
    </child>
  </object>
</interface>
```

Add these lines to the module `custom/calendar`, with a comma after the line before them,
and reload Waybar:

```jsonc
"menu": "on-click-right",
"menu-file": "$HOME/.config/waybar/calendar_menu.xml",
"menu-actions": {
  "calendar": "$HOME/.local/bin/quickshell-calendar",
  "timer": "systemd-run --user --unit=waybar-timer --on-active=10min notify-send Timer '10 minutes are over.'",
  "timestop": "systemctl --user stop waybar-timer.timer"
}
```

</details>

### Pyprland: show and hide with one click

Without Pyprland, every click on the module opens another window. As a Pyprland
scratchpad, the calendar slides in from the top, and a second click hides it.

1. Install Pyprland from the AUR, for example with `yay -S pyprland`, and
   [start `pypr` with Hyprland](https://hyprland-community.github.io/pyprland/).
2. Add this to `~/.config/pypr/config.toml`. If you have a list of `plugins`, add
   `"scratchpads"` to it instead of writing a second one:

   ```toml
   [pyprland]
   plugins = ["scratchpads"]

   [scratchpads.calendar]
   animation = "fromTop"
   command = '"$HOME/.local/bin/quickshell-calendar" --scratchpad'
   class = "quickshell.calendar"
   size = "90% 80%"
   max_size = "860px 640px"
   margin = 50
   unfocus = "hide"
   lazy = true
   ```

   The window appears in the middle of the screen, below the bar. If your module is at the
   right end of the bar, use `animation = "fromTopRight"` and a `margin` of 47, or
   `"fromTopLeft"` at the left end. For an exact place, add the distance from the left and
   the top of the screen, for example `position = "1694px 47px"`.

3. In the Waybar module, change `on-click` to `"pypr toggle calendar"`. If you added the
   menu, change `calendar` in `menu-actions` too.
4. Run `pypr reload`, then reload Waybar as above.

### Hyprland: let the windows float

These rules are for Hyprland with Lua configuration, for example in
`~/.config/hypr/hyprland.lua`. Hyprland reads them when you save the file.

```lua
hl.window_rule({
    name = "pypr-calendar-float",
    match = { class = "quickshell.calendar" },
    float = true,
    border_size = 0,
})

hl.window_rule({
    name = "calendar-window-float",
    match = { class = "quickshell.calendar.window" },
    float = true,
    center = true,
    border_size = 0,
})
```

The same samples are in the folders [waybar](waybar), [pypr](pypr) and [hypr](hypr).
[The user reference](TECHNICAL.md#desktop-integration) explains them in detail.

## What it cannot do

- Invitations from other people are view-only. You cannot answer them or invite
  guests. **Open in browser** takes you to the event.
- The repeat rule of an existing series cannot be changed. You can change its time
  and texts, or delete it.
- Microsoft events have one reminder at most.
- Microsoft Exchange accounts and calendar links (`.ics` addresses) cannot be added. If
  your organization does not allow the sign-in of GNOME Online Accounts, its calendar
  cannot be added either.
- A CalDAV server needs `https` with a valid certificate.

## Privacy

- The calendar talks only to Google Calendar (`www.googleapis.com`), Microsoft Graph
  (`graph.microsoft.com`) and your own CalDAV servers, and only for the accounts you
  added. There is no other server and no usage tracking.
- Your sign-in stays in GNOME Online Accounts. For Google and Microsoft the calendar
  asks for a short-lived access token. Nextcloud and other CalDAV servers have no such
  token, so it asks for the password and sends it only to that server. Both are kept
  in memory and never stored.
- Your events are stored unencrypted in `~/.local/share/quickshell-calendar`, in a
  folder that only your user can open.
- A reminder passes the title, time and place to `notify-send` as arguments. Other
  programs of your user can read them while the notification is being sent, and
  your notification service may keep a history.

[Privacy in detail](TECHNICAL.md#privacy) lists every file.

## Remove it

Close the calendar first. A scratchpad keeps running when it is hidden, so show it and
close it with your Hyprland key for closing windows. Then run:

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
