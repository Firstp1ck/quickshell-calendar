# Quickshell Calendar development

[README](README.md) · [User reference](TECHNICAL.md) · [Helper protocol](docs/protocol.md)

The program is QML for the window and Python 3.11+ for everything else, with the
standard library only. It runs directly from the checkout:

```sh
python3 quickshell/calendar/launcher.py
```

This opens your real accounts and stored events. A saved change is sent to the provider.
Automated checks use temporary homes and local fakes instead.

## Components

| Path in `quickshell/calendar/` | Responsibility |
| --- | --- |
| `shell.qml`, `window.qml` | Scratchpad and standalone window. Each owns one helper process |
| `App.qml` | Pages, state and messages. Plain QtQuick, so tests can load it |
| `MonthView.qml`, `TimeGrid.qml`, `EventView.qml`, `EventEditor.qml`, `AccountsView.qml`, `Versions.qml` | The pages and their parts |
| `Theme.qml` | All colors and sizes |
| `layout.js`, `words.js` | Date grid and event layout, texts |
| `helper.py` | Requests of the window, answers and background work |
| `goa.py` | Accounts, access tokens and passwords from GNOME Online Accounts |
| `transport.py`, `google.py`, `microsoft.py`, `caldav.py` | Requests to the providers |
| `ical.py` | Calendar files of CalDAV: reading, repeat rules, and changes that keep the rest of a file |
| `model.py`, `windows_zones.py` | Event shape, validation, dates and time zones |
| `store.py`, `locks.py` | SQLite database with the outbox, file locks between processes |
| `sync.py`, `send.py` | Reading ranges and sending changes |
| `agenda.py`, `reminders.py` | Waybar lines and reminders. Both read only the database |
| `launcher.py`, `deployment.py`, `config.py`, `hostenv.py` | Command line, installation, settings, environment of host programs |

`packaging/` builds the AppImage. `waybar/`, `pypr/`, `hypr/`, `desktop/` and `systemd/`
hold the samples for users.

## Rules that must hold

- QML draws and keeps drafts. It never does network, time zone or repeat calculations.
- Only a saved or confirmed change creates an outbox entry. With an empty outbox,
  nothing writes to a provider.
- Only the holder of the send lock sends. Every change carries the version the user saw,
  so a newer event is never overwritten.
- Tokens, passwords, client secrets, titles, notes and addresses never reach a log, an error text
  or `--diagnose`. The only arguments with event data are those of `notify-send` and the
  link for `xdg-open`.
- Every program of the desktop is started with `host_environment()` from `hostenv.py`,
  so the libraries of the AppImage never reach it.
- Never name a module `calendar.py`, `secrets.py` or `http.py`. The program folder comes
  first in Python's search path and would hide the standard library.

The measured behavior of both providers is in [docs/providers.md](docs/providers.md).

## Tests

```sh
python3 -m unittest discover -s tests
QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software QML_XHR_ALLOW_FILE_READ=1 \
  /usr/lib/qt6/bin/qmltestrunner -input tests
```

The Python tests need Git. The QML tests need Qt 6 with Qt Quick Test, on Arch in
`qt6-declarative`. Neither opens a window or reads your accounts. Run a single file with
`python3 -m unittest tests/test_store.py` or `-input tests/tst_month.qml`.

- `fake_provider.py` is a local server for both provider APIs. It behaves as measured
  and records every write.
- `fake_busctl.py` answers like GNOME Online Accounts.
- `fixtures/protocol/` holds one example for each message between the window and the
  helper. The Python and the QML tests both load them.
- `sample_month.py` fills a database with the made-up month that the fixtures show.

Draw the views to PNG files, without a window:

```sh
LC_ALL=en_GB.UTF-8 python3 tests/render_views.py FOLDER month week event
```

Without scene names it draws all of them. The images in `docs/images/` are the scenes
`month`, `week`, `day`, `event`, `editor-new-repeats`, `accounts` and `accounts-first`
in 860 x 640. `hover-timeline.png` is the tooltip of `agenda.py` for the same month, drawn
with Pango. Look at each new image before you commit it.

Check the samples with `desktop-file-validate desktop/quickshell-calendar.desktop` and
`systemd-analyze --user verify systemd/*`, and the scripts with
`shellcheck packaging/*.sh packaging/AppRun scripts/*.sh`.

## Build the AppImage

The recipe runs in Ubuntu 24.04 and builds for x86-64 with glibc 2.39 or newer. It pins
Quickshell 0.3.2 by commit, Qt 6.8.3, aqtinstall 3.3.0, and the checksums of the font, the
time zone data, linuxdeploy and the AppImage runtime. Ubuntu packages are not pinned, so two builds are
not identical. The artifact lists their versions. When a checksum no longer matches,
review the new file and never drop the check.

From the repository root, with Docker:

```sh
mkdir -p dist
docker run --rm --memory=5g --memory-swap=5g --cpus=2 --pids-limit=512 -e RUN_TESTS=1 -e BUILD_JOBS=2 \
  -v "$PWD:/repo:ro" -v "$PWD/dist:/output" ubuntu:24.04 \
  bash /repo/packaging/build-appimage.sh /output
```

Leave out `RUN_TESTS=1` to skip the Python and QML tests. Mount folders at `/cache` and
`/work` to keep the Qt download and the Quickshell build for the next run.

`dist/` then holds the AppImage and a tar with the sources of everything it contains,
each with a `.sha256` file. The files belong to root.

`packaging/AppRun` sets the paths of the bundled Python, Qt, QML modules and font, and
keeps the original `PATH` and `LD_LIBRARY_PATH` for host programs. The bundled Python
knows only Ubuntu's place for certificates, so `hostenv.py` looks for the bundle of the
host. The package `tzdata` is included for systems without zone data.

### Smoke test

The build ends with `packaging/smoke.py`. Repeat it with:

```sh
python3 packaging/smoke.py /absolute/path/to.AppImage
```

It uses a temporary home, fake host programs and the local provider, and Qt's offscreen
platform. It checks the helper and `--diagnose`, a sync with the Waybar line that follows,
both windows, and `--install` and `--uninstall`. Fake host programs fail when they receive
anything of the bundle's environment.

`packaging/verify-clean-runtime.sh` runs the same test in a fresh Ubuntu 24.04 container
without Python, Quickshell, zone data and OpenSSL's folder, and syncs over HTTPS with a
certificate that only the host trusts:

```sh
docker run --rm --memory=2g --memory-swap=2g --cpus=2 --pids-limit=128 \
  -v "$PWD/dist:/artifacts:ro" -v "$PWD:/repo:ro" ubuntu:24.04 \
  bash /repo/packaging/verify-clean-runtime.sh /artifacts/Quickshell_Calendar-0.1.0-x86_64.AppImage
```

The GitHub workflow runs all of this, but only when someone starts it by hand on `main`.
See [the release procedure](RELEASING.md).

## What the automated checks do not show

They do not cover a real compositor, Waybar, Pyprland, a systemd user session,
notifications or the real providers. Check these on a desktop, with a calendar made for
testing.
