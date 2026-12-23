from email.utils import formatdate
import os
from pathlib import Path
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
from transport import MAX_PAGES, ProviderError, Stopped, Transport, read_pages


class Access:
    def __init__(self, *tokens):
        self.tokens = list(tokens)

    def token(self):
        return self.tokens[0]

    def renew(self, refused):
        if self.tokens[0] == refused:
            self.tokens.pop(0)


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
        self.assertEqual(self.refused(), ("provider_error", 401))
        self.assertEqual(len(self.fake.requests), 4)

    def test_slow_dropped_and_missing_answers(self):
        with patch("transport.TIMEOUT_SECONDS", 0.2):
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
            read_pages(lambda _position: {"items": [1], "next": next(pages)}, "items", "next")
        self.assertEqual((caught.exception.code, next(pages)), ("incomplete", MAX_PAGES + 1))


if __name__ == "__main__":
    unittest.main()
