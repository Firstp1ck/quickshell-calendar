"""Accounts, access tokens and passwords from GNOME Online Accounts.

Raw replies can hold tokens, passwords and a client secret, so they never leave this module,
not even inside an error.
"""
from dataclasses import dataclass, field
import json
import re
import subprocess
import threading
from urllib.parse import urlsplit
from hostenv import host_environment

SERVICE = "org.gnome.OnlineAccounts"
ROOT = "/org/gnome/OnlineAccounts"
# Nextcloud, and "Calendar, Contacts and Files" for any other CalDAV server.
PASSWORD_PROVIDERS = ("owncloud", "webdav")
PROVIDERS = ("google", "ms_graph", *PASSWORD_PROVIDERS)
TIMEOUT_SECONDS = 20


class GoaError(RuntimeError):
    """GOA is missing, offline or refused for now. Nothing may be changed because of it."""
    code = "goa_unavailable"


class SignInNeeded(GoaError):
    code = "sign_in_needed"


@dataclass(frozen=True)
class Login:
    """What a server with a password needs."""
    address: str
    user: str
    password: str = field(repr=False)


class Goa:
    def __init__(self, busctl="busctl", timeout=TIMEOUT_SECONDS):
        self.busctl = busctl
        self.timeout = timeout
        self.lock = threading.Lock()
        self.running = set()
        self.closed = False

    def close(self):
        """End the running calls, whose programs would outlive this one, and refuse new ones."""
        with self.lock:
            self.closed = True
            for process in self.running:
                process.kill()

    def accounts(self):
        """List the calendar accounts GOA knows, with the allowed fields only."""
        objects = self._data("call", ROOT, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
        try:
            found = []
            for interfaces in objects[0].values():
                account = interfaces.get(SERVICE + ".Account")
                if account is None or account["ProviderType"]["data"] not in PROVIDERS:
                    continue
                read = lambda name, kind: self._typed(account[name]["data"], kind)
                # GOA can present one account under the address of another. The identity is the address of the sign-in.
                identity, provider = read("Identity", str), read("ProviderType", str)
                label = identity if "@" in identity else read("PresentationIdentity", str)
                if provider in PASSWORD_PROVIDERS:
                    # A user name alone can exist on several servers. The other name has the server in it.
                    identity = read("PresentationIdentity", str)
                found.append({"goa_id": read("Id", str), "provider": provider,
                              "identity": identity, "label": label,
                              "attention": read("AttentionNeeded", bool),
                              "calendar_on": not read("CalendarDisabled", bool)})
            return sorted(found, key=lambda account: account["goa_id"])
        except (AttributeError, IndexError, KeyError, TypeError):
            raise GoaError("GNOME Online Accounts gave an unexpected answer.") from None

    def token(self, goa_id):
        """Return an access token. Raise SignInNeeded, or GoaError when trying later may help."""
        try:
            data = self._data("call", self._path(goa_id), SERVICE + ".OAuth2Based", "GetAccessToken")
            return self._typed(data[0], str)
        except (GoaError, IndexError, KeyError, TypeError):
            self._check_sign_in(goa_id)
            raise GoaError("GNOME Online Accounts cannot give access right now.") from None

    def login(self, goa_id):
        """Return the address, user name and password of an account. The errors are those of token()."""
        path = self._path(goa_id)
        try:
            address, user = (self._typed(self._data("get-property", path, f"{SERVICE}.{interface}", name), str)
                             for interface, name in (("Calendar", "Uri"), ("Account", "Identity")))
            # The argument has no meaning for these accounts.
            data = self._data("call", path, SERVICE + ".PasswordBased", "GetPassword", "s", "")
            parts = urlsplit(address)
            # GOA writes the user name into the address.
            address = parts._replace(netloc=parts.netloc.rpartition("@")[2], query="", fragment="").geturl()
            return Login(address, user, self._typed(data[0], str))
        except (GoaError, IndexError, KeyError, TypeError, ValueError):
            self._check_sign_in(goa_id)
            raise GoaError("GNOME Online Accounts cannot give access right now.") from None

    def token_after_refusal(self, goa_id, refused):
        """Return a new token or login after a 401. An unchanged one means a temporary refusal."""
        self._check_sign_in(goa_id)
        token = self.login(goa_id) if isinstance(refused, Login) else self.token(goa_id)
        if token == refused:
            raise GoaError("The provider refused access for now.")
        return token

    def owner(self, goa_id):
        """The provider and the identity that a GOA ID has now."""
        names = ("ProviderType", "Identity", "PresentationIdentity")
        answers = self._answers("get-property", self._path(goa_id), SERVICE + ".Account", *names)
        try:
            provider, identity, presented = (answer["data"] for answer in answers)
            # The other name can be empty for an account that does not need it.
            return self._typed(provider, str), self._typed(presented if provider in PASSWORD_PROVIDERS else identity, str)
        except (KeyError, TypeError, ValueError):
            raise GoaError("GNOME Online Accounts gave an unexpected answer.") from None

    def _check_sign_in(self, goa_id):
        path = self._path(goa_id)
        try:
            self._data("call", path, SERVICE + ".Account", "EnsureCredentials")
        except GoaError:
            # The property below tells an expired sign-in from a missing connection.
            pass
        if self._data("get-property", path, SERVICE + ".Account", "AttentionNeeded") is True:
            raise SignInNeeded("This account needs a new sign-in.")

    @staticmethod
    def _typed(value, kind):
        if type(value) is not kind or value == "":
            raise TypeError
        return value

    @staticmethod
    def _path(goa_id):
        if not re.fullmatch(r"[A-Za-z0-9_]+", goa_id):
            raise GoaError("The account ID is not valid.")
        return f"{ROOT}/Accounts/{goa_id}"

    def _data(self, verb, *arguments):
        try:
            answer, = self._answers(verb, *arguments)
            return answer["data"]
        except (ValueError, KeyError, TypeError):
            raise GoaError("GNOME Online Accounts gave an unexpected answer.") from None

    def _answers(self, verb, *arguments):
        """The JSON lines of a call: one, or one for each property."""
        returncode, output = self._run([self.busctl, "--user", "--json=short", verb, SERVICE, *arguments])
        if returncode != 0:
            raise GoaError("GNOME Online Accounts is not available.")
        try:
            return [json.loads(line) for line in output.splitlines()]
        except ValueError:
            raise GoaError("GNOME Online Accounts gave an unexpected answer.") from None

    def _run(self, command):
        try:
            with self.lock:
                if self.closed:
                    raise GoaError("The program is ending.")
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.DEVNULL, env=host_environment())
                self.running.add(process)
        except FileNotFoundError:
            raise GoaError("busctl is missing. It is part of systemd.") from None
        except OSError:
            raise GoaError("GNOME Online Accounts did not answer.") from None
        try:
            with process:
                try:
                    output, _ = process.communicate(timeout=self.timeout)
                    return process.returncode, output
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
                    raise GoaError("GNOME Online Accounts did not answer.") from None
        finally:
            with self.lock:
                self.running.discard(process)
