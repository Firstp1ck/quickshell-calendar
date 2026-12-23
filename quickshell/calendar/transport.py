"""Requests to one provider for one account. Reads are repeated after a temporary problem, writes never.

An error carries a code and a status only: never a token, an address or an answer.
"""
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from email.utils import parsedate_to_datetime
from functools import cached_property
from http.client import HTTPException
import json
from socket import SHUT_RDWR
from ssl import SSLCertVerificationError
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener, getproxies
import hostenv

TIMEOUT_SECONDS = 10
TRIES = 3
AT_ONCE = 3
MAX_PAGES = 20
# A provider that asks for a longer pause is left alone until the next sync.
MAX_PAUSE_SECONDS = 30
# Any other status says nothing certain about a change, also when it means success.
DONE = {"POST": (200, 201), "PATCH": (200,), "DELETE": (204,)}
RATE_LIMITS = {"rateLimitExceeded", "userRateLimitExceeded"}


class ProviderError(RuntimeError):
    """`code` is one of the problems in docs/protocol.md, `status` the HTTP status if there was one."""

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
    """`access` gives the token, and another one after a 401. If that is refused too, it is told so.

    `slots` limits the requests at once.
    """
    timeout = TIMEOUT_SECONDS
    # What a certificate that does not fit means. Google and Microsoft always have a valid one, so it is the network.
    bad_certificate = "offline"

    def __init__(self, address, access, slots=None, stop=None):
        self.address = address
        self.access = access
        self.slots = slots or threading.BoundedSemaphore(AT_ONCE)
        self.stop = stop or threading.Event()
        # Whether the provider gave any answer, also a refusal.
        self.answered = False

    def get(self, target, query=None, headers=None):
        """Read a path below the API address, or a paging link, which must stay there too."""
        url = target if "://" in target else self.address + target
        if not url.startswith(self.address + "/"):
            raise ProviderError("provider_error")
        if query:
            url += "?" + urlencode(query)
        return _json(self._read(url, headers)[2])

    def _read(self, url, headers=None, method="GET", data=None, good=(200,)):
        for tries in range(1, TRIES + 1):
            status, reply_headers, body = self._ask(url, headers, method, data)
            if status in good:
                return status, reply_headers, body
            limited = _is_limited(status, body)
            pause = _pause(reply_headers.get("Retry-After"), tries)
            if not (limited or status >= 500) or tries == TRIES or pause > MAX_PAUSE_SECONDS:
                raise ProviderError("no_access" if status in (403, 404, 410) and not limited else "provider_error", status)
            if self.stop.wait(pause):
                raise Stopped

    def write(self, method, path, body=None, query=None, headers=None):
        """Send one change, once. Return the answer, or None when it is empty.

        See not_applied() for what an error says about the change.
        """
        url = self.address + path + ("?" + urlencode(query) if query else "")
        answer = self._change(url, {"Content-Type": "application/json", **(headers or {})}, method,
                              None if body is None else json.dumps(body).encode(), DONE[method])
        return _json(answer) if answer else None

    def _change(self, url, headers, method, data, done):
        status, _, answer = self._ask(url, headers, method, data)
        if status in done:
            return answer
        if _is_limited(status, answer) or status == 408 or not 400 <= status < 500:
            raise ProviderError("provider_error", status)
        raise ProviderError("no_access" if status in (403, 404, 410) else "refused", status)

    def _ask(self, url, headers=None, method="GET", data=None):
        """Send a request, and once more with another token after a 401, which means that nothing was done."""
        for renewed in (False, True):
            token = self.access.token()
            answer = self._send(url, token, headers or {}, method, data)
            self.answered = True
            if answer[0] != 401:
                return answer
            if not renewed:
                self.access.renew(token)
        self.access.refused_again(token)
        raise ProviderError("sign_in_needed", 401)

    @property
    def secure(self):
        return self.address.startswith("https:")

    @cached_property
    def _opener(self):
        secure = [_Https(context=hostenv.tls_context())] if self.secure else []
        # Only this computer is reached over http, and a proxy elsewhere would see the password.
        proxies = {scheme: proxy for scheme, proxy in getproxies().items() if scheme == "https"}
        return build_opener(_NoRedirect, _Http, ProxyHandler(proxies), *secure)

    def _send(self, url, token, headers, method, data):
        """Answer within the time limit, however slowly the parts of an answer arrive.

        The request runs in a thread of its own, because urllib limits only each single wait, and the search for
        the address of a host not at all.
        """
        with self.slots:
            if self.stop.is_set():
                raise Stopped
            answer, line = Future(), _Line()

            def run():
                try:
                    answer.set_result(self._exchange(url, token, headers, method, data, line))
                except Exception as exc:
                    answer.set_exception(exc)
            threading.Thread(target=run, daemon=True).start()
            try:
                return answer.result(self.timeout)
            except TimeoutError:
                raise ProviderError("provider_error" if line.cut() else "offline") from None

    def _authorization(self, _url, token):
        return f"Bearer {token}"

    def _exchange(self, url, token, headers, method, data, line):
        try:
            request = Request(url, data, {"Authorization": self._authorization(url, token), **headers}, method=method)
            request.line = line
            with self._opener.open(request, timeout=self.timeout) as reply:
                # Unlike read1(), this raises an error for an answer that is shorter than announced.
                return reply.status, reply.headers, reply.read()
        except HTTPError as error:
            with error:
                return error.code, error.headers, _error_body(error)
        except URLError as error:
            if isinstance(error.reason, SSLCertVerificationError):
                raise ProviderError(self.bad_certificate) from None
            # The connection can also break while the request is being sent, and then it may have arrived.
            raise ProviderError("provider_error" if line.complete else "offline") from None
        except (HTTPException, OSError, ValueError):
            # A ValueError may quote the token or the address.
            raise ProviderError("provider_error") from None
        finally:
            line.close()


class _Line:
    """The connection of one request, which can be cut from another thread at any time."""

    def __init__(self):
        self.lock = threading.Lock()
        self.socket = None
        self.complete = self.given_up = False

    def opened(self, connection):
        """Note a new connection, before any proxy tunnel and encryption."""
        with self.lock:
            if self.given_up:
                connection.close()
                raise TimeoutError
            # Encryption takes the socket itself away.
            self.socket = connection.dup()
        return connection

    def completed(self):
        with self.lock:
            if self.given_up:
                # The request, and the token in it, must not reach the provider any more.
                raise TimeoutError
            self.complete = True

    def cut(self):
        """End whatever is under way. Return whether the request could be sent."""
        with self.lock:
            self.given_up = True
            if self.socket:
                with suppress(OSError):
                    self.socket.shutdown(SHUT_RDWR)
            return self.complete

    def close(self):
        with self.lock:
            if self.socket:
                self.socket.close()
                self.socket = None


class _WithLine:
    def do_open(self, connection_class, request, **options):
        class Connection(connection_class):
            def connect(self):
                create = self._create_connection
                self._create_connection = lambda *arguments: request.line.opened(create(*arguments))
                super().connect()
                request.line.completed()
        return super().do_open(Connection, request, **options)


class _Http(_WithLine, HTTPHandler):
    pass


class _Https(_WithLine, HTTPSHandler):
    pass


def _error_body(error):
    try:
        return error.read()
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


def own_answer(answer, name, value):
    """The answer to a change, unless it is about another event."""
    if answer[name] != value:
        raise ProviderError("provider_error", 200)
    return answer


def not_applied(error):
    """Whether a failed write surely changed nothing. Otherwise the provider has to be asked what it has."""
    return error.code in ("offline", "insecure", "sign_in_needed", "refused") or error.status is not None and 400 <= error.status < 500 \
        and error.status != 408


def _is_limited(status, body):
    return status == 429 or status == 403 and bool(_google_reasons(body) & RATE_LIMITS)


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
        if not isinstance(page.get(items), list):
            raise ProviderError("provider_error", 200)
        found += page[items]
        position = page.get(following)
        if position is None:
            return found
        if not isinstance(position, str) or not position:
            raise ProviderError("provider_error", 200)
    raise ProviderError("incomplete")


@contextmanager
def expected_answer():
    """Report an answer in an unknown shape without quoting it."""
    try:
        yield
    except (AttributeError, LookupError, OverflowError, TypeError, ValueError):
        raise ProviderError("provider_error", 200) from None
