"""Installation for one user: program, command, menu entry, icon, sync timer and reminder service."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import config
from hostenv import host_environment
from locks import Busy, ReadLock, SendLock, WindowLock
from store import DATABASE, ReadOnlyStore, StoreError, data_folder, prepare_folder

MARKER = "# Managed by Quickshell Calendar\n"
SHELL_MARKER = "#!/bin/sh\n" + MARKER
SYNC, TIMER, REMINDERS = ("quickshell-calendar-sync.service", "quickshell-calendar-sync.timer",
                          "quickshell-calendar-reminders.service")
PROGRAM_FILES = (".py", ".qml", ".js", ".svg")
DATA_FILES = (DATABASE, DATABASE + "-wal", DATABASE + "-shm", "accounts.lock", "read.lock", "send.lock", "window.lock")
# This file in a folder says that the whole folder may be removed.
FOLDER_MARKER = ".quickshell-calendar"
SYSTEMCTL_SECONDS = 30
LOCK_SECONDS = 10


class DeploymentError(RuntimeError):
    pass


class SystemctlMissing(DeploymentError):
    pass


def command_path():
    return Path.home() / ".local/bin/quickshell-calendar"


def entry_path():
    return data_folder().parent / "applications/quickshell-calendar.desktop"


def icon_path():
    return data_folder().parent / "icons/hicolor/scalable/apps/quickshell-calendar.svg"


def unit_path(name):
    return config.config_path().parents[1] / "systemd/user" / name


def _write(target, content, mode=0o644):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content.encode() if isinstance(content, str) else content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def _owned(path, marker=MARKER):
    return path.is_file() and not path.is_symlink() and path.read_bytes().startswith(marker.encode())


def _owned_folder(path):
    return path.is_dir() and not path.is_symlink() and _owned(path / FOLDER_MARKER)


def _remove_staging(staged):
    """The marker goes last, so that an interrupted removal can be finished later."""
    for path in staged.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.name != FOLDER_MARKER:
            path.unlink()
    (staged / FOLDER_MARKER).unlink()
    staged.rmdir()


def _staging(root):
    """A new folder of our own, after removing those an interrupted run left behind."""
    for left in root.glob(".app-*"):
        if _owned_folder(left):
            _remove_staging(left)
    staged = Path(tempfile.mkdtemp(prefix=".app-", dir=root))
    _write(staged / FOLDER_MARKER, MARKER)
    return staged


def _exists(path):
    return path.exists() or path.is_symlink()


def _digest(content):
    return hashlib.sha256(content).hexdigest()


def _manifest():
    """What the last installation left behind, or None."""
    path = data_folder() / ".installed"
    if not _owned(path):
        return None
    try:
        return json.loads(path.read_text().removeprefix(MARKER))
    except ValueError:
        raise DeploymentError(f"The installation record is damaged: {path}") from None


def _quoted(value, *more):
    """A quoted argument for a unit file. `more` characters get a backslash too."""
    if any(character in value for character in "\r\n\0"):
        raise DeploymentError("Installation paths cannot contain line breaks.")
    for character in ("\\", '"', *more):
        value = value.replace(character, "\\" + character)
    return '"' + value.replace("%", "%%") + '"'


def units():
    """The unit files by name. The samples in systemd/ are the same."""
    command = '"%h/.local/bin/quickshell-calendar"'
    # The user's systemd does not know folders that only the shell sets.
    folders = "".join(f"Environment={_quoted(f'{name}={os.environ[name]}')}\n"
                      for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME") if os.environ.get(name))
    return {
        SYNC: MARKER + f"""[Unit]
Description=Sync Quickshell Calendar once

[Service]
Type=oneshot
{folders}ExecStart={command} --sync
TimeoutStartSec=10min
""",
        TIMER: MARKER + """[Unit]
Description=Sync Quickshell Calendar every 15 minutes

[Timer]
OnCalendar=*:0/15
Persistent=true

[Install]
WantedBy=timers.target
""",
        REMINDERS: MARKER + f"""[Unit]
Description=Reminders of Quickshell Calendar
StartLimitIntervalSec=5min
StartLimitBurst=5

[Service]
{folders}ExecStart={command} --reminders
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
""",
    }


def systemctl(*arguments):
    try:
        subprocess.run(["systemctl", "--user", *arguments], check=True, env=host_environment(), timeout=SYSTEMCTL_SECONDS,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except FileNotFoundError:
        raise SystemctlMissing("systemctl is missing.") from None
    except subprocess.TimeoutExpired:
        raise DeploymentError(f"systemctl {arguments[0]} did not answer in time.") from None
    except subprocess.CalledProcessError as exc:
        raise DeploymentError(f"systemctl {' '.join(arguments)} failed: {exc.stderr.strip()}") from None


def switch_timer(enabled):
    """Let the timer follow the setting `background_sync`."""
    if enabled:
        systemctl("enable", TIMER)
        # Unlike `enable --now`, this also takes over a changed unit file.
        systemctl("restart", TIMER)
    else:
        systemctl("disable", "--now", TIMER)


def install_app():
    """Install or update. Return problems that leave the window usable but the background work off."""
    root, source = data_folder(), Path(__file__).resolve().parent
    files = units()
    # Everything is checked before the first change.
    manifest = _manifest()
    ours = {root / ".installed": MARKER, entry_path(): MARKER, command_path(): SHELL_MARKER,
            **{unit_path(name): MARKER for name in files}}
    for path, marker in ours.items():
        if _exists(path) and not _owned(path, marker):
            raise DeploymentError(f"This file belongs to something else and is not replaced: {path}")
    if _exists(root / "app") and not _owned_folder(root / "app"):
        raise DeploymentError(f"This folder belongs to something else and is not replaced: {root / 'app'}")
    image = (source / "icon.svg").read_bytes()
    icon = icon_path()
    # Also the icon of an earlier version, so that an interrupted update can be repeated.
    icons = sorted({_digest(image), *(manifest["icons"] if manifest else ())})
    if _exists(icon) and (icon.is_symlink() or _digest(icon.read_bytes()) not in icons):
        raise DeploymentError(f"This icon belongs to something else and is not replaced: {icon}")

    prepare_folder(root)
    # Written first, so that an interrupted installation can be repeated or removed.
    _write(root / ".installed", MARKER + json.dumps({"icons": icons}) + "\n")
    command = _install_program(root, source)
    _write(icon, image)
    _write(command_path(), SHELL_MARKER + f'exec {shlex.join(command)} "$@"\n', 0o755)
    _write(entry_path(), MARKER + f"""[Desktop Entry]
Type=Application
Name=Quickshell Calendar
Comment=Appointments of several calendar accounts, also offline
Exec={_quoted(str(command_path()), "$", "`").replace(chr(92), chr(92) * 2)}
Icon=quickshell-calendar
Terminal=false
Categories=Office;Calendar;
StartupWMClass=quickshell.calendar.window
""")
    for name, text in files.items():
        _write(unit_path(name), text)
    settings, _, problem = config.load()
    problems = [problem["message"]] if problem else []
    try:
        systemctl("daemon-reload")
        switch_timer(settings.background_sync)
        systemctl("enable", REMINDERS)
        systemctl("restart", REMINDERS)
    except DeploymentError as exc:
        # A folder set only in the shell is unknown to systemd, so the note says where the units are.
        problems.append(f"Background sync or reminders are not running. Their units are in {unit_path(TIMER).parent}. {exc}")
    return problems


def _install_program(root, source):
    """Copy the program next to the installed one, then swap them. Return the command that starts it."""
    target, bundle = root / "app", os.getenv("APPDIR")
    command = [str(target / "AppRun")] if bundle else [sys.executable, str(target / "launcher.py")]
    if target in (source, bundle and Path(bundle).resolve()):
        return command
    staged = _staging(root)
    try:
        if bundle:
            shutil.copytree(bundle, staged / "new", symlinks=True)
        else:
            (staged / "new").mkdir()
            for path in source.iterdir():
                if path.is_file() and path.suffix in PROGRAM_FILES:
                    shutil.copy2(path, staged / "new" / path.name)
        _write(staged / "new" / FOLDER_MARKER, MARKER)
        if target.exists():
            target.rename(staged / "old")
        (staged / "new").rename(target)
    finally:
        _remove_staging(staged)
    return command


def open_edits(folder):
    """How many edits were not sent, or None when the database cannot tell."""
    if not (folder / DATABASE).exists():
        return 0
    try:
        with ReadOnlyStore(folder, earlier=True) as store:
            return sum(store.edit_counts().values())
    except (StoreError, sqlite3.Error):
        return None


def edits_note(count):
    return "It is not known whether edits are waiting." if count is None else f"Unsent edits: {count}."


def uninstall_app():
    """Remove what install_app() made. Settings and the database stay. Return problems."""
    manifest = _manifest()
    if manifest is None:
        raise DeploymentError(f"There is no installation in {data_folder()}.")
    problems = []
    names = [name for name in units() if _owned(unit_path(name))]
    if names:
        try:
            systemctl("disable", "--now", *names)
        except SystemctlMissing as exc:
            problems.append(f"The background programs may still be running. {exc}")
        except DeploymentError as exc:
            raise DeploymentError(f"Nothing was removed, because the background programs did not stop. Try again later. {exc}") from None
        for name in names:
            unit_path(name).unlink()
        try:
            systemctl("daemon-reload")
        except DeploymentError as exc:
            problems.append(str(exc))
    for path, marker in ((entry_path(), MARKER), (command_path(), SHELL_MARKER)):
        if _owned(path, marker):
            path.unlink()
    icon = icon_path()
    if icon.is_file() and not icon.is_symlink() and _digest(icon.read_bytes()) in manifest["icons"]:
        icon.unlink()
    # Moved first, because an interrupted removal could take the marker and leave the rest.
    staged, program = _staging(data_folder()), data_folder() / "app"
    if _owned_folder(program):
        program.rename(staged / "old")
    elif _exists(program):
        problems.append(f"This folder belongs to something else and was kept: {program}")
    _remove_staging(staged)
    (data_folder() / ".installed").unlink()
    return problems


def uninstall_and_purge(force=False):
    """Remove the program and the stored calendars. Refuse while a window is open, or edits are waiting unless forced."""
    folder = data_folder()
    if not folder.is_dir():
        raise DeploymentError(f"There is no data in {folder}.")
    window = WindowLock(folder)
    try:
        window.__enter__()
    except Busy:
        raise DeploymentError("Close the calendar first, also when it is a hidden scratchpad. Nothing was removed.") from None
    # Only a window can save edits, and none can start while its lock is held.
    try:
        _refuse_open_edits(folder, force)
        problems = _purge(folder)
    finally:
        window.__exit__()
    try:
        folder.rmdir()
    except OSError:
        problems.append(f"Other files are left in {folder}.")
    return problems


def _purge(folder):
    with SendLock(folder, LOCK_SECONDS), ReadLock(folder, LOCK_SECONDS):
        problems = uninstall_app() if _manifest() is not None else []
        for name in DATA_FILES:
            (folder / name).unlink(missing_ok=True)
    return problems


def _refuse_open_edits(folder, force):
    count = open_edits(folder)
    if count != 0 and not force:
        raise DeploymentError(f"{edits_note(count)} Nothing was removed. Add --force to delete everything.")
