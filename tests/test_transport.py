from email.utils import formatdate
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import time
import traceback
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_provider import FakeProvider
from hostenv import CertificateError
from transport import MAX_PAGES, ProviderError, Stopped, Transport, not_applied, read_pages


class Access:
    def __init__(self, *tokens):
        self.tokens = list(tokens)

    def token(self):
        return self.tokens[0]

    def renew(self, refused):
        if self.tokens[0] == refused:
            self.tokens.pop(0)

    def refused_again(self, refused):
        self.tokens.remove(refused)


class TransportTest(unittest.TestCase):
    def setUp(self):
        self.fake = self.enterContext(FakeProvider())
        self.fake.add_calendar("google", "home", "Home")
        self.fake.add_calendar("ms_graph", "home", "Home")
        self.access = Access("marker-token-1", "marker-token-3")
        self.transport = Transport(self.fake.google, self.access)
        self.addCleanup(lambda: self.assertEqual(self.fake.writes, []))

    def get(self):
        return self.transport.get("/calendars/home", {"note": "private"})

    def refused(self, call=None):
        """The error of a request, after checking that it shows nothing private."""
        with self.assertRaises(ProviderError) as caught:
            (call or self.get)()
        shown = "".join(traceback.format_exception(caught.exception))
        for private in ("marker-token", "private", "127.0.0.1"):
            self.assertNotIn(private, shown)
        return caught.exception.code, caught.exception.status

    def test_temporary_refusals_are_tried_three_times(self):
        for fault in ({"status": 429}, {"status": 503}, {"status": 403, "reason": "rateLimitExceeded"},
                      {"status": 403, "reason": "userRateLimitExceeded"}):
            with self.subTest(**fault):
                self.fake.requests.clear()
                self.fake.fault(**fault, headers={"Retry-After": "0"}, times=2)
                self.assertEqual(self.get()["summary"], "Home")
                self.assertEqual(len(self.fake.requests), 3)
                self.fake.fault(**fault, headers={"Retry-After": "0"}, times=3)
                self.assertEqual(self.refused(), ("provider_error", fault["status"]))
                self.assertEqual((len(self.fake.requests), self.fake.faults), (6, []))

    def test_retry_after_is_kept(self):
        self.fake.fault(status=429, headers={"Retry-After": "1"})
        began = time.monotonic()
        self.get()
        self.assertGreaterEqual(time.monotonic() - began, 1)
        self.fake.fault(status=503, headers={"Retry-After": formatdate(time.time() + 3, usegmt=True)})
        began = time.monotonic()
        self.get()
        self.assertGreaterEqual(time.monotonic() - began, 1.5)
        self.fake.requests.clear()
        self.fake.fault(status=429, headers={"Retry-After": "3600"})
        self.assertEqual(self.refused(), ("provider_error", 429))
        self.assertEqual(len(self.fake.requests), 1)

    def test_final_refusals_are_not_repeated(self):
        for status, code in ((400, "provider_error"), (403, "no_access"), (404, "no_access"), (410, "no_access")):
            with self.subTest(status=status):
                self.fake.requests.clear()
                self.fake.fault(status=status)
                self.assertEqual(self.refused(), (code, status))
                self.assertEqual(len(self.fake.requests), 1)

    def test_one_new_token_after_a_401(self):
        self.fake.tokens = {"marker-token-3"}
        self.assertEqual(self.get()["summary"], "Home")
        self.assertEqual([each["status"] for each in self.fake.requests], [401, 200])
        self.fake.tokens = set()
        self.access.tokens = ["marker-token-1", "marker-token-2", "marker-token-3"]
        self.assertEqual(self.refused(), ("sign_in_needed", 401))
        self.assertEqual((len(self.fake.requests), self.access.tokens), (4, ["marker-token-3"]))

    def test_one_time_limit_for_the_whole_answer(self):
        with patch("transport.Transport.timeout", 1):
            for fault in ({"delay": 0.8, "cut": 3}, {"delay": 0.8, "cut": 3, "status": 400}, {"delay": 3}):
                with self.subTest(**fault):
                    self.fake.fault(**fault)
                    began = time.monotonic()
                    self.assertEqual(self.refused(), ("provider_error", None))
                    self.assertLess(time.monotonic() - began, 1.5)

    def test_a_connection_that_is_not_made_in_time_sends_nothing(self):
        connect = socket.create_connection

        def slow(*arguments, **more):
            time.sleep(1.5)
            return connect(*arguments, **more)
        with patch("transport.Transport.timeout", 0.3), patch("socket.create_connection", slow):
            began = time.monotonic()
            self.assertEqual(self.refused(), ("offline", None))
            self.assertLess(time.monotonic() - began, 1.2)
            time.sleep(1.7)
        self.assertEqual(self.fake.requests, [])

    def test_an_unfinished_tunnel_or_handshake_is_closed(self):
        for begin, proxy in ((b"HTTP/1.1 200 OK\r\nX-Slow: ", True), (b"", False)):
            with self.subTest(proxy=proxy), socket.create_server(("127.0.0.1", 0)) as server, \
                    patch("transport.Transport.timeout", 0.3), patch.dict(os.environ, no_proxy="", NO_PROXY=""):
                address = f"127.0.0.1:{server.getsockname()[1]}"
                if proxy:
                    os.environ["https_proxy"] = "http://" + address
                received, ended = [], []

                def trickle(client):
                    with client:
                        received.append(client.recv(65536))
                        client.sendall(begin)
                        client.settimeout(0.05)
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            try:
                                if begin:
                                    client.sendall(b"x")
                                if not (more := client.recv(65536)):
                                    break
                                received.append(more)
                            except TimeoutError:
                                continue
                            except OSError:
                                break
                        else:
                            return
                        ended.append(True)

                def accept():
                    for _ in range(4):
                        threading.Thread(target=trickle, args=(server.accept()[0],), daemon=True).start()
                threading.Thread(target=accept, daemon=True).start()
                transport = Transport("https://calendar.invalid" if proxy else "https://" + address, self.access)
                for _ in range(4):
                    self.assertEqual(self.refused(lambda: transport.get("/x")), ("offline", None))
                deadline = time.monotonic() + 2
                while len(ended) < 4 and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(len(ended), 4)
                self.assertNotIn(b"marker-token", b"".join(received))

    def test_a_proxy_from_the_environment_is_used(self):
        with patch.dict(os.environ, http_proxy=self.fake.address, no_proxy=""):
            transport = Transport(self.fake.google.replace("127.0.0.1", "calendar.invalid"), self.access)
            self.fake.fault(status=404)
            with self.assertRaises(ProviderError) as caught:
                transport.get("/calendars/home")
        self.assertEqual((caught.exception.status, len(self.fake.requests)), (404, 1))

    def test_a_short_answer_is_an_error(self):
        # A complete answer that is not JSON would be reported with its status 200.
        self.fake.fault(cut=0)
        self.assertEqual(self.refused(), ("provider_error", None))

    def test_slow_dropped_and_missing_answers(self):
        with patch("transport.Transport.timeout", 0.2):
            self.fake.fault(delay=1)
            began = time.monotonic()
            self.assertEqual(self.refused(), ("provider_error", None))
            self.assertLess(time.monotonic() - began, 0.9)
        self.fake.fault(drop=True)
        self.assertEqual(self.refused(), ("provider_error", None))
        gone = FakeProvider()
        gone.server.server_close()
        self.transport = Transport(gone.google, self.access)
        self.assertEqual(self.refused(), ("offline", None))

    def test_redirects_are_not_followed(self):
        with FakeProvider() as other:
            self.fake.fault(status=302, headers={"Location": f"{other.google}/users/me/calendarList"})
            self.assertEqual(self.refused(), ("provider_error", 302))
            self.assertEqual(other.requests, [])

    def test_links_stay_below_the_api_address(self):
        for link in ("https://evil.example.com/calendar/v3/x", self.fake.address + "/other", self.fake.google + "@example.com/x",
                     self.fake.google.replace("http:", "https:") + "/x"):
            with self.subTest(link=link):
                self.assertEqual(self.refused(lambda: self.transport.get(link)), ("provider_error", None))
        self.assertEqual(self.fake.requests, [])

    def test_three_requests_at_once(self):
        running, most, lock = 0, 0, threading.Lock()
        respond = self.fake.respond

        def counted(*request):
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            try:
                return respond(*request)
            finally:
                with lock:
                    running -= 1
        self.fake.respond = counted
        self.fake.fault(delay=0.2, times=6)
        threads = [threading.Thread(target=self.get, daemon=True) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual((most, len(self.fake.requests)), (3, 6))

    def test_stopping_ends_a_pause(self):
        self.fake.fault(status=429, headers={"Retry-After": "20"})
        timer = threading.Timer(0.2, self.transport.stop.set)
        timer.start()
        self.addCleanup(timer.join, 5)
        began = time.monotonic()
        with self.assertRaises(Stopped):
            self.get()
        self.assertLess(time.monotonic() - began, 5)

    def test_a_missing_certificate_bundle_is_named(self):
        with patch.dict(os.environ), patch("hostenv.certificate_bundle", side_effect=CertificateError("missing")):
            with self.assertRaises(CertificateError):
                Transport("https://calendar.invalid", self.access).get("/x")

    def test_page_limit(self):
        pages = iter(range(1, 100))
        with self.assertRaises(ProviderError) as caught:
            read_pages(lambda _position: {"items": [1], "next": str(next(pages))}, "items", "next")
        self.assertEqual((caught.exception.code, next(pages)), ("incomplete", MAX_PAGES + 1))

    def test_every_page_needs_its_list(self):
        for pages in ([{}], [{"items": None}], [{"items": {}}], [{"items": [1], "next": "2"}, {}],
                      *([{"items": [], "next": wrong}] for wrong in (0, 1, "", False, [], {}))):
            with self.subTest(pages=pages), self.assertRaises(ProviderError) as caught:
                read_pages(lambda _position, left=iter(pages): next(left), "items", "next")
            self.assertEqual((caught.exception.code, caught.exception.status), ("provider_error", 200))


class WriteTest(unittest.TestCase):
    """A change is sent once. The error tells whether it can have arrived."""

    def setUp(self):
        self.fake = self.enterContext(FakeProvider())
        self.fake.add_calendar("google", "home", "Home")
        self.transport = Transport(self.fake.google, Access("marker-token-1", "marker-token-2", "marker-token-3"))

    def write(self):
        return self.transport.write("POST", "/calendars/home/events", {
            "id": "abcde", "start": {"date": "2026-03-10"}, "end": {"date": "2026-03-11"}}, {"sendUpdates": "none"})

    def failure(self, **fault):
        self.fake.writes.clear()
        self.fake.fault(**fault)
        with self.assertRaises(ProviderError) as caught:
            self.write()
        self.assertEqual(len(self.fake.writes), 1)
        return caught.exception.code, not_applied(caught.exception)

    def test_an_answer(self):
        self.assertEqual(self.write()["id"], "abcde")
        write, = self.fake.writes
        self.assertEqual((write["query"], write["headers"]["Content-Type"]), ({"sendUpdates": "none"}, "application/json"))
        self.assertIsNone(self.transport.write("DELETE", "/calendars/home/events/abcde"))

    def test_a_refusal_changed_nothing(self):
        for status, reason, code in ((400, None, "refused"), (409, None, "refused"), (412, None, "refused"), (403, None, "no_access"),
                                     (404, None, "no_access"), (410, None, "no_access"), (429, None, "provider_error"),
                                     (403, "rateLimitExceeded", "provider_error")):
            with self.subTest(status=status, reason=reason):
                self.assertEqual(self.failure(status=status, reason=reason), (code, True))

    def test_everything_else_may_have_arrived(self):
        for fault in ({"status": 500}, {"status": 503}, {"status": 408}, {"status": 302, "headers": {"Location": "/"}}, {"drop": True}):
            with self.subTest(**fault):
                self.assertFalse(self.failure(**fault)[1])
        with patch("transport.Transport.timeout", 0.3):
            self.assertEqual(self.failure(delay=1), ("provider_error", False))

    def test_only_the_expected_success_settles_a_change(self):
        for method, statuses in (("POST", (202, 204)), ("PATCH", (201, 202, 204)), ("DELETE", (200, 202))):
            for status in statuses:
                with self.subTest(method=method, status=status):
                    self.fake.fault(method=method, status=status)
                    with self.assertRaises(ProviderError) as caught:
                        self.transport.write(method, "/calendars/home/events/abcde", {})
                    self.assertEqual((caught.exception.code, not_applied(caught.exception)), ("provider_error", False))

    def test_no_connection(self):
        self.transport.address = "http://127.0.0.1:1"
        with self.assertRaises(ProviderError) as caught:
            self.write()
        self.assertEqual((caught.exception.code, not_applied(caught.exception), self.transport.answered), ("offline", True, False))

    def test_a_connection_that_breaks_while_sending(self):
        # The provider may have read enough of it.
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        server.settimeout(5)

        def hang_up():
            connection, _ = server.accept()
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            connection.recv(100)
            connection.close()
        thread = threading.Thread(target=hang_up, daemon=True)
        thread.start()
        self.transport.address = f"http://127.0.0.1:{server.getsockname()[1]}"
        with self.assertRaises(ProviderError) as caught:
            self.transport.write("POST", "/calendars/home/events", {"description": "x" * 20_000_000})
        thread.join(5)
        self.assertEqual((caught.exception.code, not_applied(caught.exception)), ("provider_error", False))

    def test_a_new_token_after_a_401(self):
        self.fake.tokens = {"marker-token-2"}
        self.assertEqual(self.write()["id"], "abcde")
        self.assertEqual([each["status"] for each in self.fake.writes], [401, 200])
        self.fake.tokens = set()
        with self.assertRaises(ProviderError) as caught:
            self.write()
        self.assertEqual((caught.exception.code, not_applied(caught.exception)), ("sign_in_needed", True))


if __name__ == "__main__":
    unittest.main()
