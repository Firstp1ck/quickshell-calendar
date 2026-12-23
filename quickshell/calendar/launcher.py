#!/usr/bin/env python3
"""The command quickshell-calendar."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import sys
import agenda
import config
from deployment import REMINDERS, TIMER, DeploymentError, edits_note, install_app, open_edits, uninstall_and_purge, uninstall_app
from goa import Goa, GoaError
from hostenv import CertificateError, certificate_bundle, host_environment
from locks import Busy, ReadLock
import reminders
from store import DATABASE, ReadOnlyStore, StoreError, data_folder, prepare_folder
from sync import ADDRESSES, Sync
from version import __version__

RESOURCES = Path(__file__).resolve().parent
HOST_PROGRAMS = ("busctl", "gnome-online-accounts-gtk", "gnome-control-center", "notify-send", "pypr", "systemctl",
                 "waybar", "xdg-open")
STATE_SECONDS = 10


class LaunchError(RuntimeError):
    pass


def sync_once(folder, goa, addresses):
    """One pass. When another one is running, that one is enough."""
    lock = ReadLock(prepare_folder(folder))
    try:
        lock.__enter__()
    except Busy:
        return
    try:
        Sync(folder, goa, addresses).run()
    finally:
        lock.__exit__()


def diagnose(folder, goa, desktop):
    """The state of everything the program needs, without names, addresses, titles, paths or tokens."""
    settings, _, problem = config.load()
    path = host_environment().get("PATH", os.defpath)
    report = {
        "version": __version__, "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "quickshell": bool(shutil.which("qs")),
        "programs": {name: bool(shutil.which(name, path=path)) for name in HOST_PROGRAMS},
        "settings": {"usable": problem is None, "background_sync": settings.background_sync, "reminders": settings.reminders},
        "sync_timer": _unit_state(TIMER), "reminder_service": _unit_state(REMINDERS),
    }
    try:
        report["online_accounts"] = {"reachable": True, "accounts": len(goa.accounts())}
    except GoaError:
        report["online_accounts"] = {"reachable": False}
    try:
        desktop.markup()
        report["notifications"] = "available"
    except reminders.NotificationError as exc:
        report["notifications"] = str(exc)
    try:
        certificate_bundle()
        report["certificates"] = True
    except CertificateError:
        report["certificates"] = False
    report["database"] = _database_state(folder)
    return report


def _unit_state(name):
    def ask(question):
        try:
            answer = subprocess.run(["systemctl", "--user", question, name], env=host_environment(), timeout=STATE_SECONDS,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            return answer.stdout.strip() or "unknown"
        except (OSError, subprocess.TimeoutExpired):
            return "unknown"
    return {"enabled": ask("is-enabled"), "active": ask("is-active")}


def _database_state(folder):
    if not (folder / DATABASE).exists():
        return {"state": "missing"}
    try:
        with ReadOnlyStore(folder) as store:
            return {"state": "usable", "calendars": len(store.calendars()), "edits": store.edit_counts(),
                    "accounts": [{"provider": row["provider"], "state": row["state"], "sign_in_needed": bool(row["attention"]),
                                  "problem": row["problem"], "synced_at": row["synced_at"]} for row in store.accounts()]}
    except StoreError:
        return {"state": "other version"}
    except sqlite3.Error as exc:
        return {"state": "unusable", "error": type(exc).__name__}


def open_window(name):
    quickshell = shutil.which("qs")
    if not quickshell:
        raise LaunchError("Quickshell is missing. Use the AppImage or install Quickshell first.")
    os.execv(quickshell, [quickshell, "-n", "-p", str(RESOURCES / name)])


def read_arguments():
    parser = argparse.ArgumentParser(prog="quickshell-calendar", description="Quickshell Calendar. Without an option it opens the window.")
    mode = parser.add_mutually_exclusive_group()
    for option, text in (("--scratchpad", "open the window for the Pyprland scratchpad"),
                         ("--hide-scratchpad", argparse.SUPPRESS),
                         ("--sync", "send waiting edits and read all accounts once"),
                         ("--waybar", "write the lines for a Waybar module"),
                         ("--reminders", "show reminders until ended"),
                         ("--diagnose", "check programs, accounts and stored data; shows no personal data"),
                         ("--install", "install or update the program for this user"),
                         ("--uninstall", "remove the program; settings and stored calendars stay")):
        mode.add_argument(option, action="store_true", help=text)
    parser.add_argument("--purge-data", action="store_true", help="with --uninstall: also delete the stored calendars")
    parser.add_argument("--force", action="store_true", help="with --purge-data: also when edits were not sent")
    parser.add_argument("--version", action="version", version=__version__)
    arguments = parser.parse_args()
    if arguments.purge_data and not arguments.uninstall:
        parser.error("--purge-data needs --uninstall")
    if arguments.force and not arguments.purge_data:
        parser.error("--force needs --purge-data")
    return arguments


def main():
    arguments = read_arguments()
    problems = []
    if arguments.hide_scratchpad:
        subprocess.run(["pypr", "hide", "calendar"], env=host_environment(), timeout=STATE_SECONDS, check=True)
    elif arguments.sync:
        sync_once(data_folder(), Goa(), ADDRESSES)
    elif arguments.waybar:
        agenda.main()
    elif arguments.reminders:
        reminders.main()
    elif arguments.diagnose:
        report = diagnose(data_folder(), Goa(), reminders.Desktop())
        print(json.dumps(report, indent=2))
        return 0 if report["settings"]["usable"] and report["database"]["state"] in ("usable", "missing") else 1
    elif arguments.install:
        problems = install_app()
        print("Installed Quickshell Calendar, its menu entry, the sync timer and the reminder service.")
    elif arguments.uninstall and arguments.purge_data:
        problems = uninstall_and_purge(arguments.force)
        print("Removed Quickshell Calendar and its stored calendars. The settings file was kept.")
    elif arguments.uninstall:
        waiting = open_edits(data_folder())
        problems = uninstall_app()
        print("Removed Quickshell Calendar. Settings and stored calendars were kept.")
        if waiting != 0:
            problems.append(f"{edits_note(waiting)} Edits are sent only after the calendar is installed again.")
    else:
        open_window("shell.qml" if arguments.scratchpad else "window.qml")
    for problem in problems:
        print(f"Note: {problem}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (LaunchError, DeploymentError, StoreError, Busy, OSError, subprocess.SubprocessError) as error:
        print(f"Quickshell Calendar: {error}", file=sys.stderr)
        sys.exit(1)
    except sqlite3.Error as error:
        print(f"Quickshell Calendar: the database cannot be used ({type(error).__name__}).", file=sys.stderr)
        sys.exit(1)
