import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import traceback
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_busctl import CLIENT_SECRET, account, write_state
from goa import Goa, GoaError, SignInNeeded

FAKE = str(ROOT / "tests/fake_busctl.py")


class GoaTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state.json"
        environment = patch.dict(os.environ, FAKE_BUSCTL_STATE=str(self.state))
        environment.start()
        self.addCleanup(environment.stop)
        self.goa = Goa(FAKE)

    def methods(self):
        calls = Path(f"{self.state}.calls").read_text().splitlines()
        return [json.loads(call)[6] for call in calls]

    def test_lists_only_calendar_providers_and_allowed_fields(self):
        write_state(self.state, [account("account_2", "ms_graph", "b@example.com", label="anna@example.com", attention=True),
                                 account("account_1", calendar_disabled=True), account("account_3", "imap_smtp"),
                                 account("account_4", "ms_graph", "1a2b", label="Bea")])
        self.assertEqual(self.goa.accounts(), [
            {"goa_id": "account_1", "provider": "google", "identity": "anna@example.com", "label": "anna@example.com",
             "attention": False, "calendar_on": False},
            {"goa_id": "account_2", "provider": "ms_graph", "identity": "b@example.com", "label": "b@example.com",
             "attention": True, "calendar_on": True},
            {"goa_id": "account_4", "provider": "ms_graph", "identity": "1a2b", "label": "Bea",
             "attention": False, "calendar_on": True}])

    def test_unreachable_is_an_error_and_not_an_empty_list(self):
        write_state(self.state, [account("account_1")], available=False)
        with self.assertRaises(GoaError):
            self.goa.accounts()
        with self.assertRaises(GoaError):
            Goa("/absent/busctl").accounts()
        write_state(self.state, [account("account_1")], delay=5)
        with self.assertRaises(GoaError):
            Goa(FAKE, timeout=0.3).accounts()

    def test_token_errors_tell_expired_sign_in_from_offline(self):
        write_state(self.state, [account("account_1")])
        self.assertEqual(self.goa.token("account_1"), "marker-token-1")
        self.assertEqual(self.methods(), ["GetAccessToken"])
        write_state(self.state, [account("account_1", token_error=True, ensure_error=True, attention_after_ensure=True)])
        with self.assertRaises(SignInNeeded):
            self.goa.token("account_1")
        write_state(self.state, [account("account_1", token_error=True, ensure_error=True)])
        with self.assertRaises(GoaError) as caught:
            self.goa.token("account_1")
        self.assertNotIsInstance(caught.exception, SignInNeeded)

    def test_refused_token(self):
        write_state(self.state, [account("account_1", token_after_ensure="marker-token-2")])
        self.assertEqual(self.goa.token_after_refusal("account_1", "marker-token-1"), "marker-token-2")
        # GOA does not renew a token that looks valid, so the same token means "try later".
        write_state(self.state, [account("account_1")])
        with self.assertRaises(GoaError) as caught:
            self.goa.token_after_refusal("account_1", "marker-token-1")
        self.assertNotIsInstance(caught.exception, SignInNeeded)
        write_state(self.state, [account("account_1", attention_after_ensure=True)])
        with self.assertRaises(SignInNeeded):
            self.goa.token_after_refusal("account_1", "marker-token-1")

    def test_owner(self):
        write_state(self.state, [account("account_1", "ms_graph", "b@example.com")])
        self.assertEqual(self.goa.owner("account_1"), ("ms_graph", "b@example.com"))
        self.assertEqual(self.methods(), ["ProviderType"])
        write_state(self.state, [])
        with self.assertRaises(GoaError):
            self.goa.owner("account_1")

    def test_closing_ends_a_running_call_and_allows_no_other(self):
        write_state(self.state, [account("account_1")], delay=20)
        timer = threading.Timer(0.5, self.goa.close)
        timer.start()
        self.addCleanup(timer.join, 5)
        began = time.monotonic()
        for _ in range(2):
            with self.assertRaises(GoaError):
                self.goa.token("account_1")
        self.assertLess(time.monotonic() - began, 5)

    def test_secrets_stay_out_of_errors_and_arguments(self):
        write_state(self.state, [account("account_1", token_error=True, ensure_error=True)])
        try:
            self.goa.token("account_1")
        except GoaError:
            shown = traceback.format_exc()
        # The identity has the wrong type here, while the reply still holds the client secret.
        write_state(self.state, [account("account_1", identity=3)])
        try:
            self.goa.accounts()
        except GoaError:
            shown += traceback.format_exc()
        self.assertIn("unexpected answer", shown)
        self.assertNotIn(CLIENT_SECRET, shown)
        write_state(self.state, [account("account_1", token_after_ensure="marker-token-2")])
        self.goa.token_after_refusal("account_1", self.goa.token("account_1"))
        self.assertNotIn("marker-", Path(f"{self.state}.calls").read_text())

    def test_account_ids_cannot_leave_their_path(self):
        write_state(self.state, [])
        with self.assertRaises(GoaError):
            self.goa.token("../other")
        self.assertFalse(Path(f"{self.state}.calls").exists())


if __name__ == "__main__":
    unittest.main()
