"""Exercise a packaged calendar with local fakes and a temporary home, without a visible window.

Usage: smoke.py IMAGE [CERTIFICATE KEY]. With a certificate that the system trusts, the sync uses HTTPS.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import signal
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "tests"), str(REPO / "quickshell/calendar")]
from fake_busctl import account, write_state
from fake_provider import FakeProvider
from version import __version__

SECONDS = 60
# The offscreen platform says this about every window.
EXPECTED_WARNING = "This plugin does not support setting window masks"
UNITS = ("quickshell-calendar-sync.service", "quickshell-calendar-sync.timer", "quickshell-calendar-reminders.service")

# A host program fails when it is started with anything of the bundle in its environment.
HOST_PROGRAM = """#!/bin/sh
if env | grep -E '^(APPDIR|APPIMAGE|PYTHONHOME|LD_LIBRARY_PATH|FONTCONFIG_FILE|QML2?_IMPORT_PATH|QT_PLUGIN_PATH)=' >> "{log}.leaks" ||
    [ "$PATH" != "{path}" ]; then
    echo "$0 $PATH" >> "{log}.leaks"
    exit 1
fi
echo "{name} $*" >> "{log}"
{action}
"""
SYNC = """
import sys
sys.path.insert(0, {program!r})
from goa import Goa
from launcher import sync_once
from store import data_folder
sync_once(data_folder(), Goa(), {{"google": {address!r}}})
"""


class Smoke:
    def __init__(self, image, home, certificate):
        self.image, self.home, self.certificate = image, home, certificate
        self.log, self.state = home / "host.log", home / "goa.json"
        for name in ("bin", "run", "tmp"):
            (home / name).mkdir(mode=0o700)
        path = f"{home / 'bin'}:/usr/bin:/bin"
        # Any request that leaves this computer ends at a closed port.
        nowhere = "http://127.0.0.1:9"
        self.env = {
            "HOME": str(home), "PATH": path, "TMPDIR": str(home / "tmp"), "LANG": "C.UTF-8", "TZ": "Europe/Zurich",
            "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "data"), "XDG_RUNTIME_DIR": str(home / "run"),
            "XDG_CACHE_HOME": str(home / "cache"), "XDG_STATE_HOME": str(home / "state"),
            "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software", "FAKE_BUSCTL_STATE": str(self.state),
            "http_proxy": nowhere, "https_proxy": nowhere, "no_proxy": "127.0.0.1,localhost", "APPIMAGE_EXTRACT_AND_RUN": "1"}
        unpacking = {name: value for name, value in self.env.items() if name != "APPIMAGE_EXTRACT_AND_RUN"}
        subprocess.run([image, "--appimage-extract"], cwd=home, env=unpacking, stdout=subprocess.DEVNULL, timeout=SECONDS, check=True)
        self.app = home / "squashfs-root"
        self.program = self.app / "usr/share/quickshell-calendar"
        python = f"PYTHONHOME='{self.app}/usr' LD_LIBRARY_PATH='{self.app}/usr/lib' exec '{self.app}/usr/bin/python3'"
        for name, action in (("busctl", f"{python} '{REPO}/tests/fake_busctl.py' \"$@\""), ("systemctl", "echo enabled"),
                             ("notify-send", ""), ("xdg-open", "")):
            program = home / "bin" / name
            program.write_text(HOST_PROGRAM.format(log=self.log, path=path, name=name, action=action))
            program.chmod(0o755)
        # The environment of the shipped AppRun, with another program than the launcher.
        self.runner = self.app / "run-python"
        text = (self.app / "AppRun").read_text()
        assert text.count('"$APPDIR/usr/share/quickshell-calendar/launcher.py" ') == 1, text
        self.runner.write_text(text.replace('"$APPDIR/usr/share/quickshell-calendar/launcher.py" ', ""))
        self.runner.chmod(0o755)

    def run(self, *command, **more):
        done = subprocess.run([str(each) for each in command], env=self.env, cwd=self.home, capture_output=True, text=True,
                              timeout=SECONDS, **more)
        assert done.returncode == 0, f"{command}: {done.returncode}\n{done.stdout}{done.stderr}"
        return done.stdout

    def calls(self, text):
        return sum(text in line for line in self.log.read_text().splitlines()) if self.log.exists() else 0

    def helper_and_diagnosis(self):
        write_state(self.state, [account("account_1")])
        assert self.run(self.image, "--version").strip() == __version__
        report = json.loads(self.run(self.image, "--diagnose"))
        assert report["quickshell"] and report["python"].startswith("3.12."), report
        assert report["online_accounts"] == {"reachable": True, "accounts": 1}, report
        assert report["programs"]["busctl"] and report["database"] == {"state": "missing"}, report
        hello = self.run(self.runner, "-u", self.program / "helper.py", input='{"id":1,"request":"hello"}\n')
        reply = next(message for message in map(json.loads, hello.splitlines()) if message.get("reply") == 1)
        assert reply["ok"] and reply["version"] == __version__ and reply["zone"] == "Europe/Zurich", reply

    def sync_and_timeline(self):
        start = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(hours=1)
        with FakeProvider() as fake:
            address = fake.google
            if self.certificate:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(*self.certificate)
                fake.server.socket = context.wrap_socket(fake.server.socket, server_side=True)
                address = address.replace("http://127.0.0.1", "https://localhost")
            fake.add_calendar("google", "home", "Home", main=True)
            fake.add_event("google", "home", {"summary": "Smoke test lunch", "start": {"dateTime": start.isoformat()},
                                              "end": {"dateTime": (start + timedelta(hours=1)).isoformat()}})
            self.run(self.runner, "-c", SYNC.format(program=str(self.program), address=address))
            assert fake.requests and not fake.writes, (fake.requests, fake.writes)
        with sqlite3.connect(self.home / "data/quickshell-calendar/calendar.sqlite3") as database:
            assert database.execute("SELECT title FROM event").fetchall() == [("Smoke test lunch",)]
        with self.started("--waybar") as (process, output):
            wait_for(lambda: output.read_text().endswith("\n"), process, output)
        line = json.loads(output.read_text().splitlines()[0])
        assert line["text"] and "Smoke test lunch" in line["tooltip"], line

    def windows(self):
        # Without an account the window has nothing to sync, so it never looks for a provider.
        write_state(self.state, [])
        for option in ((), ("--scratchpad",)):
            before = self.calls("GetManagedObjects")
            with self.started(*option) as (process, output):
                # The window asks for the accounts only after the helper answered `hello`.
                wait_for(lambda: self.calls("GetManagedObjects") > before, process, output)
                # An update while the window is open must not load the new files into it.
                page = self.program / "AccountsView.qml"
                page.write_text(page.read_text() + "\n")
                time.sleep(2)
                assert process.poll() is None, output.read_text()
            text = output.read_text()
            assert "Reloading" not in text, text
            problems = [line for line in text.splitlines() if (" ERROR" in line or " WARN" in line) and EXPECTED_WARNING not in line]
            assert "Configuration Loaded" in text and not problems, text

    def started(self, *option):
        return Started([str(self.app / "AppRun"), *option], self.env, self.home)

    def installation(self):
        command, data = self.home / ".local/bin/quickshell-calendar", self.home / "data/quickshell-calendar"
        units = [self.home / "config/systemd/user" / name for name in UNITS]
        self.run(self.image, "--install")
        assert (data / "app/AppRun").is_file() and all(unit.is_file() for unit in units)
        assert self.calls("systemctl --user enable") == 2, self.log.read_text()
        # From here on the unpacked copy does the work, not the image.
        assert self.run(command, "--version").strip() == __version__
        assert json.loads(self.run(command, "--diagnose"))["database"]["state"] == "usable"
        self.run(command, "--uninstall")
        assert not command.exists() and not (data / "app").exists() and not any(unit.exists() for unit in units)
        assert (data / "calendar.sqlite3").is_file()
        # As the button Install does it in the window.
        answer = self.run(self.runner, "-u", self.program / "helper.py", input='{"id":1,"request":"install"}\n')
        reply = next(message for message in map(json.loads, answer.splitlines()) if message.get("reply") == 1)
        assert reply["ok"] and reply["installed"] and not reply["problem"], reply
        assert self.run(command, "--version").strip() == __version__
        self.run(self.image, "--uninstall", "--purge-data")
        assert not command.exists() and not data.exists(), sorted(data.rglob("*"))


class Started:
    """A running program that is always ended, together with the programs it started."""

    def __init__(self, command, env, home):
        self.command, self.env, self.output = command, env, home / "output.txt"

    def __enter__(self):
        with self.output.open("w") as stream:
            self.process = subprocess.Popen(self.command, env=self.env, stdin=subprocess.DEVNULL, stdout=stream,
                                            stderr=subprocess.STDOUT, start_new_session=True)
        return self.process, self.output

    def __exit__(self, *_):
        for number, seconds in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
            try:
                os.killpg(self.process.pid, number)
                self.process.wait(seconds)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass


def wait_for(happened, process, output):
    deadline = time.monotonic() + SECONDS
    while not happened():
        if process.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError(f"{process.args} did not work:\n{output.read_text()}")
        time.sleep(0.1)


def main():
    image, *certificate = sys.argv[1:]
    with tempfile.TemporaryDirectory() as home:
        smoke = Smoke(str(Path(image).resolve()), Path(home), certificate)
        for step in (smoke.helper_and_diagnosis, smoke.sync_and_timeline, smoke.windows, smoke.installation):
            step()
            print(f"AppImage smoke: {step.__name__.replace('_', ' ')} passed", flush=True)
        leaks = Path(f"{smoke.log}.leaks").read_text()
        assert not leaks, leaks
    print(f"AppImage smoke: everything passed, sync over {'HTTPS' if certificate else 'HTTP'}")


if __name__ == "__main__":
    main()
