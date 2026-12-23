"""Accounts and access tokens from GNOME Online Accounts.

Raw replies can hold tokens and a client secret, so they never leave this module,
not even inside an error.
"""
import json
import re
import subprocess
from hostenv import host_environment

SERVICE = "org.gnome.OnlineAccounts"
ROOT = "/org/gnome/OnlineAccounts"
PROVIDERS = ("google", "ms_graph")
TIMEOUT_SECONDS = 20


class GoaError(RuntimeError):
    """GOA is missing, offline or refused for now. Nothing may be changed because of it."""
    code = "goa_unavailable"


class SignInNeeded(GoaError):
    code = "sign_in_needed"


class Goa:
    def __init__(self, busctl="busctl", timeout=TIMEOUT_SECONDS):
        self.busctl = busctl
        self.timeout = timeout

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
                found.append({"account_id": read("Id", str), "provider": read("ProviderType", str),
                              "identity": read("Identity", str), "label": read("PresentationIdentity", str),
                              "attention": read("AttentionNeeded", bool),
                              "calendar_on": not read("CalendarDisabled", bool)})
            return sorted(found, key=lambda account: account["account_id"])
        except (AttributeError, IndexError, KeyError, TypeError):
            raise GoaError("GNOME Online Accounts gave an unexpected answer.") from None

    def token(self, account_id):
        """Return an access token. Raise SignInNeeded, or GoaError when trying later may help."""
        try:
            data = self._data("call", self._path(account_id), SERVICE + ".OAuth2Based", "GetAccessToken")
            return self._typed(data[0], str)
        except (GoaError, IndexError, KeyError, TypeError):
            self._check_sign_in(account_id)
            raise GoaError("GNOME Online Accounts cannot give access right now.") from None

    def token_after_refusal(self, account_id, refused):
        """Return a new token after a 401. An unchanged token means a temporary refusal."""
        self._check_sign_in(account_id)
        token = self.token(account_id)
        if token == refused:
            raise GoaError("The provider refused access for now.")
        return token

    def _check_sign_in(self, account_id):
        path = self._path(account_id)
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
    def _path(account_id):
        if not re.fullmatch(r"[A-Za-z0-9_]+", account_id):
            raise GoaError("The account ID is not valid.")
        return f"{ROOT}/Accounts/{account_id}"

    def _data(self, verb, *arguments):
        command = [self.busctl, "--user", "--json=short", verb, SERVICE, *arguments]
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=self.timeout, env=host_environment())
        except FileNotFoundError:
            raise GoaError("busctl is missing. It is part of systemd.") from None
        except (OSError, subprocess.SubprocessError):
            raise GoaError("GNOME Online Accounts did not answer.") from None
        if result.returncode != 0:
            raise GoaError("GNOME Online Accounts is not available.")
        try:
            return json.loads(result.stdout)["data"]
        except (ValueError, KeyError, TypeError):
            raise GoaError("GNOME Online Accounts gave an unexpected answer.") from None
