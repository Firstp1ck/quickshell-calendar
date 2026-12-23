#!/usr/bin/env python3
"""Answer like `busctl --user --json=short` for GNOME Online Accounts.

The file named by FAKE_BUSCTL_STATE holds {"available": bool, "delay": seconds, "accounts": [...]}, where an
account has the fields of account() below. Every call is appended to the same path with ".calls" added.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sys
import time

CLIENT_SECRET = "marker-client-secret"


def account(account_id, provider="google", identity="anna@example.com", **changes):
    return {"id": account_id, "provider": provider, "identity": identity, "label": identity, "attention": False,
            "calendar_disabled": False, "token": "marker-token-1", "token_error": False, "ensure_error": False,
            "attention_after_ensure": None, "token_after_ensure": None, "uri": None, "user": None, **changes}


def password_account(account_id, address, provider="webdav", user="anna", **changes):
    """An account with a password, which takes the place of the token. GOA writes the user name into the address."""
    scheme, _, rest = address.partition("://")
    host = rest.partition("/")[0]
    return account(account_id, provider, f"{user}@{host}", **{"user": user, "uri": f"{scheme}://{user}@{rest}", **changes})


def write_state(path, accounts, available=True, delay=0):
    Path(path).write_text(json.dumps({"available": available, "delay": delay, "accounts": accounts}))


@contextmanager
def locked(path):
    """Calls for two accounts run at the same time, and one must not undo or half read what the other writes."""
    with open(f"{path}.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def managed_objects(accounts):
    value = lambda kind, data: {"type": kind, "data": data}
    objects = {}
    for each in accounts:
        objects[f"/org/gnome/OnlineAccounts/Accounts/{each['id']}"] = {
            "org.gnome.OnlineAccounts.Account": {
                "Id": value("s", each["id"]), "ProviderType": value("s", each["provider"]),
                "Identity": value("s", each["user"] or each["identity"]), "PresentationIdentity": value("s", each["label"]),
                "AttentionNeeded": value("b", each["attention"]),
                "CalendarDisabled": value("b", each["calendar_disabled"])},
            "org.gnome.OnlineAccounts.OAuth2Based": {"ClientId": value("s", "client"),
                                                     "ClientSecret": value("s", CLIENT_SECRET)},
            "org.gnome.OnlineAccounts.Calendar": {"AcceptSslErrors": value("b", False)}}
    return {"type": "a{oa{sa{sv}}}", "data": [objects]}


def fail(text):
    print(text, file=sys.stderr)
    sys.exit(1)


def main():
    path = Path(os.environ["FAKE_BUSCTL_STATE"])
    arguments = sys.argv[1:]
    with open(f"{path}.calls", "a") as calls:
        calls.write(json.dumps(arguments) + "\n")
    with locked(path):
        state = json.loads(path.read_text())
    time.sleep(state["delay"])
    if not state["available"]:
        fail("Call failed: The name org.gnome.OnlineAccounts was not provided by any .service files")
    if arguments[:2] != ["--user", "--json=short"] or arguments[3] != "org.gnome.OnlineAccounts":
        fail("Unknown command")
    verb, object_path, method = arguments[2], arguments[4], arguments[6]
    if (verb, method) == ("call", "GetManagedObjects"):
        reply = managed_objects(state["accounts"])
    else:
        found = next((each for each in state["accounts"] if each["id"] == object_path.rsplit("/", 1)[1]), None)
        if found is None:
            fail("Call failed: No such object path")
        if (verb, method) == ("get-property", "AttentionNeeded"):
            reply = {"type": "b", "data": found["attention"]}
        elif (verb, arguments[6:]) == ("get-property", ["ProviderType", "Identity", "PresentationIdentity"]):
            # The real program writes one line for each property.
            print(json.dumps({"type": "s", "data": found["provider"]}))
            print(json.dumps({"type": "s", "data": found["user"] or found["identity"]}))
            reply = {"type": "s", "data": found["label"]}
        elif (verb, arguments[5:]) == ("get-property", ["org.gnome.OnlineAccounts.Account", "Identity"]):
            reply = {"type": "s", "data": found["user"]}
        elif (verb, arguments[5:]) == ("get-property", ["org.gnome.OnlineAccounts.Calendar", "Uri"]) and not found["calendar_disabled"]:
            reply = {"type": "s", "data": found["uri"]}
        elif (verb, arguments[5:]) == ("call", ["org.gnome.OnlineAccounts.PasswordBased", "GetPassword", "s", ""]):
            if found["token_error"]:
                fail(f"Call failed: password refused {CLIENT_SECRET}")
            reply = {"type": "s", "data": [found["token"]]}
        elif (verb, method) == ("call", "GetAccessToken"):
            if found["token_error"]:
                fail(f"Call failed: token refused {CLIENT_SECRET}")
            reply = {"type": "si", "data": [found["token"], 3599]}
        elif (verb, method) == ("call", "EnsureCredentials"):
            with locked(path):
                state = json.loads(path.read_text())
                found = next(each for each in state["accounts"] if each["id"] == found["id"])
                for name in ("attention", "token"):
                    if found[f"{name}_after_ensure"] is not None:
                        found[name] = found[f"{name}_after_ensure"]
                path.write_text(json.dumps(state))
            if found["ensure_error"]:
                fail(f"Call failed: credentials refused {CLIENT_SECRET}")
            reply = {"type": "i", "data": [3599]}
        else:
            fail("Unknown command")
    print(json.dumps(reply, separators=(",", ":")))


if __name__ == "__main__":
    main()
