"""JSON requests to one provider for one account.

An error carries a code and a status only: never a token, an address or an answer.
"""
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from functools import cached_property
from http.client import HTTPException
import json
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
import hostenv

TIMEOUT_SECONDS = 10
TRIES = 3
AT_ONCE = 3
MAX_PAGES = 20
# A provider that asks for a longer pause is left alone until the next sync.
MAX_PAUSE_SECONDS = 30
RATE_LIMITS = {"rateLimitExceeded", "userRateLimitExceeded"}


class ProviderError(RuntimeError):
    """`code` is one of the account problems in docs/protocol.md, `status` the HTTP status if there was one."""

    def __init__(self, code, status=None):
        super().__init__(f"{code} {status}" if status else code)
        self.code = code
        self.status = status


class Stopped(RuntimeError):
    """The program is ending. This says nothing about the account."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


class Transport:
    """`access` gives the token, and another one after a 401. `slots` limits the requests at once."""

    def __init__(self, address, access, slots=None, stop=None):
        self.address = address
        self.access = access
        self.slots = slots or threading.BoundedSemaphore(AT_ONCE)
        self.stop = stop or threading.Event()

    def get(self, target, query=None, headers=None):
        """Read a path below the API address, or a paging link, which must stay there too."""
        url = target if "://" in target else self.address + target
        if not url.startswith(self.address + "/"):
            raise ProviderError("provider_error")
        if query:
            url += "?" + urlencode(query)
        renewed, tries = False, 0
        while True:
            token = self.access.token()
            status, reply_headers, body = self._send(url, token, headers or {})
            if status == 200:
                return _json(body)
            if status == 401 and not renewed:
                self.access.renew(token)
                renewed = True
                continue
            tries += 1
            limited = status == 429 or status == 403 and _google_reasons(body) & RATE_LIMITS
            pause = _pause(reply_headers.get("Retry-After"), tries)
            if not (limited or status >= 500) or tries == TRIES or pause > MAX_PAUSE_SECONDS:
                raise ProviderError("no_access" if status in (403, 404, 410) and not limited else "provider_error", status)
            if self.stop.wait(pause):
                raise Stopped

    @cached_property
    def _opener(self):
        secure = [HTTPSHandler(context=hostenv.tls_context())] if self.address.startswith("https:") else []
        return build_opener(_NoRedirect, *secure)

    def _send(self, url, token, headers):
        with self.slots:
            if self.stop.is_set():
                raise Stopped
            deadline = time.monotonic() + TIMEOUT_SECONDS
            try:
                request = Request(url, headers={"Authorization": f"Bearer {token}", **headers})
                with self._opener.open(request, timeout=TIMEOUT_SECONDS) as reply:
                    return reply.status, reply.headers, _read(reply, deadline)
            except HTTPError as error:
                with error:
                    return error.code, error.headers, _error_body(error, deadline)
            except URLError:
                raise ProviderError("offline") from None
            except (HTTPException, OSError, ValueError):
                # A ValueError may quote the token or the address.
                raise ProviderError("provider_error") from None


def _read(reply, deadline):
    parts = []
    while part := reply.read1(65536):
        parts.append(part)
        if time.monotonic() > deadline:
            raise TimeoutError
    return b"".join(parts)


def _error_body(error, deadline):
    try:
        return _read(error, deadline)
    except (HTTPException, OSError):
        return b""


def _json(body):
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        answer = None
    if not isinstance(answer, dict):
        raise ProviderError("provider_error", 200)
    return answer


def _google_reasons(body):
    try:
        return {error["reason"] for error in json.loads(body)["error"]["errors"]}
    except (KeyError, RecursionError, TypeError, ValueError):
        return set()


def _pause(retry_after, tries):
    """Seconds to wait before the next try. Retry-After holds seconds or a date."""
    try:
        if retry_after.isdecimal():
            return int(retry_after)
        return max(0, parsedate_to_datetime(retry_after).timestamp() - time.time())
    except (AttributeError, OverflowError, TypeError, ValueError):
        return 2 ** (tries - 1)


def read_pages(read, items, following):
    """Collect the `items` of every page. `read` gets None first, and then what `following` names."""
    found, position = [], None
    for _ in range(MAX_PAGES):
        page = read(position)
        found += page.get(items, [])
        position = page.get(following)
        if not position:
            return found
    raise ProviderError("incomplete")


@contextmanager
def expected_answer():
    """Report an answer in an unknown shape without quoting it."""
    try:
        yield
    except (AttributeError, LookupError, OverflowError, TypeError, ValueError):
        raise ProviderError("provider_error", 200) from None
