"""The helper's answers, the fixtures and docs/protocol.md have to agree."""
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "quickshell/calendar")]
from fake_busctl import write_state
from goa import Goa
from helper import PROBLEMS, Helper
import model
import sample_month
from store import Store
from version import __version__

FIXTURES = {path.stem: json.loads(path.read_text()) for path in sorted((ROOT / "tests/fixtures/protocol").glob("*.json"))}
DOCUMENT = (ROOT / "docs/protocol.md").read_text()
# The series that the dates of the team meeting in the sample month belong to.
TEAM = model.event(
    provider_event_id="team", version='"team-7"', title="Team meeting", location="Online", notes="Join online: room 4", all_day=False,
    starts="2026-01-05T08:00:00Z", ends="2026-01-05T08:45:00Z", zone=sample_month.ZONE, series_id="team", guests=6, reminders=[],
    link="https://calendar.example.com/team", notes_view_only="online_meeting")


def events_in(value):
    """Every event object anywhere in a message."""
    if isinstance(value, list):
        return [event for each in value for event in events_in(each)]
    if not isinstance(value, dict):
        return []
    return ([value] if "notes_view_only" in value else []) + [event for each in value.values() for event in events_in(each)]


class ProtocolTest(unittest.TestCase):
    def test_helper_answers_exactly_like_the_fixtures(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "goa.json"
            write_state(state, sample_month.GOA_ACCOUNTS)
            # At this moment every stored month is fresh, so that nothing is read.
            with patch.dict(os.environ, TZ=sample_month.ZONE, XDG_CONFIG_HOME=folder, FAKE_BUSCTL_STATE=str(state)), \
                    patch("model.now", return_value=sample_month.READ_AT), patch.object(Helper, "background") as background, \
                    patch("sync.Sync.read_series", return_value=TEAM):
                sample_month.seed(Path(folder) / "data")
                output = io.BytesIO()
                helper = Helper(Path(folder) / "data", Goa(str(ROOT / "tests/fake_busctl.py")), output, {})
                ready = [each for each in FIXTURES.values()
                         if (each["wave"] in ("1", "3") or "event" in each.get("reply", ())) and "request" in each]
                ready.sort(key=lambda each: each["request"]["id"])
                # test_helper.py covers those that start something outside the helper.
                self.assertEqual({each["request"]["request"] for each in ready} | {"sync", "open_link", "open_accounts", "install"}, {*helper.requests, "dance"})
                sending = {"save_event", "delete_event", "resolve_conflict", "send_edits"}
                for fixture in ready:
                    output.seek(0)
                    output.truncate()
                    background.reset_mock()
                    helper.answer(json.dumps(fixture["request"]).encode())
                    expected = dict(fixture["reply"])
                    if "version" in expected:
                        expected["version"] = __version__
                    with self.subTest(request=fixture["request"]["request"]):
                        self.assertEqual([json.loads(line) for line in output.getvalue().splitlines()],
                                         [*fixture.get("pushes", []), expected])
                        self.assertEqual(background.call_count, int(fixture["request"]["request"] in sending and expected["ok"]))

    def test_status_is_like_the_fixture(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, TZ=sample_month.ZONE):
            with Store(sample_month.seed(Path(folder) / "data")) as store:
                # The edit of the removed account is held once that account is back.
                back = {**sample_month.OLD_ACCOUNT, "id": "account_9", "calendar_disabled": True}
                store.apply_accounts([sample_month.listed(each) for each in (*sample_month.GOA_ACCOUNTS, back)])
                for account_id in (sample_month.ANNA, sample_month.WORK):
                    store.record_sync(account_id, "offline")
                helper = Helper(store.folder, None, io.BytesIO(), {})
                self.assertEqual(helper.status(store), FIXTURES["push_status"]["push"])

    def test_every_request_and_push_has_a_fixture(self):
        requests = {each["request"]["request"] for each in FIXTURES.values() if "request" in each}
        self.assertEqual(requests - {"dance"}, {
            "save_event", "delete_event", "load_series", "resolve_conflict", "discard_edit", "send_edits", "sync", "open_link", "event", "open_accounts", "install", "hello", "accounts", "calendars", "range", "set_calendar_visible", "set_account_enabled", "settings", "save_settings"})
        self.assertEqual({each["push"]["event"] for each in FIXTURES.values() if "push" in each}, {"changed", "status"})
        for name, fixture in FIXTURES.items():
            with self.subTest(fixture=name):
                if "request" in fixture:
                    self.assertEqual(fixture["reply"]["reply"], fixture["request"]["id"])
                if "reply" in fixture and not fixture["reply"]["ok"]:
                    extra = {"field"} if fixture["reply"]["code"] == "invalid" else set()
                    self.assertEqual(set(fixture["reply"]), {"reply", "ok", "code", "message"} | extra)

    def test_events_have_one_shape(self):
        text, flag, number, nothing = str, bool, int, type(None)
        event = {"key": text, "calendar": (text, nothing), "account": text, "color": text, "version": text, "title": text,
                 "location": text, "notes": text, "all_day": flag, "start_date": text, "start_time": (text, nothing),
                 "end_date": text, "end_time": (text, nothing), "reminders": (list, nothing), "repeat": (dict, nothing), "series": flag,
                 "notes_formatted": flag, "guests": number, "organizer": (text, nothing), "link": flag,
                 "view_only": (dict, nothing), "notes_view_only": (dict, nothing), "edit": (dict, nothing)}
        edit = {"operation_id": text, "operation": text, "scope": text, "state": text, "code": (text, nothing),
                "message": (text, nothing), "changed": list, "choices": list, "theirs": (dict, nothing),
                "calendar_name": text, "account_label": text}
        found = events_in(list(FIXTURES.values()))
        self.assertGreater(len(found), 30)
        for each in found:
            with self.subTest(title=each["title"]):
                self.check(each, event)
                self.assertEqual(each["all_day"], each["start_time"] is None and each["end_time"] is None)
                if each["edit"]:
                    self.check(each["edit"], edit)
                    theirs = each["edit"]["theirs"]
                    if theirs:
                        self.check(theirs, {name: event[name] for name in ("version", "guests", *model.TEXTS, *model.LOCAL_TIMES, "reminders")})

    def check(self, value, shape):
        self.assertEqual(set(value), set(shape))
        for name, kinds in shape.items():
            self.assertIsInstance(value[name], kinds, name)

    def test_editor_fields_can_be_read(self):
        for name in ("save_event_new", "save_event_change", "save_event_series"):
            with self.subTest(fixture=name):
                request = FIXTURES[name]["request"]
                self.assertEqual(set(request["fields"]), set(model.EDITOR_FIELDS))
                model.read_fields(request["fields"], sample_month.ZONE)
        broken = FIXTURES["error_invalid"]
        with self.assertRaises(model.Invalid) as caught:
            model.read_fields(broken["request"]["fields"], sample_month.ZONE)
        self.assertEqual((str(caught.exception), caught.exception.field), (broken["reply"]["message"], broken["reply"]["field"]))

    def test_the_month_shows_every_state(self):
        reply = FIXTURES["range"]["reply"]
        edits = [each["edit"] for each in reply["events"] if each["edit"]]
        self.assertEqual({each["state"] for each in edits}, {"waiting", "failed", "conflict"})
        self.assertEqual({each["operation"] for each in edits}, {"create", "update", "delete"})
        self.assertIn(None, [each["theirs"] for each in edits if each["state"] == "conflict"])
        self.assertGreaterEqual(len({each["color"] for each in reply["events"]}), 3)
        colors = {each["account"]: each["color"] for each in FIXTURES["accounts"]["reply"]["accounts"]}
        self.assertEqual({each["account"]: each["color"] for each in reply["events"]}, colors)
        self.assertEqual({each["state"] for each in FIXTURES["accounts"]["reply"]["accounts"]}, {"active", "removed"})

    def test_document_names_every_field_and_code(self):
        def names(value):
            if isinstance(value, list):
                return set().union(*map(names, value))
            return set(value).union(*map(names, value.values())) if isinstance(value, dict) else set()
        used = names([[fixture.get(part) for part in ("request", "reply", "push", "pushes")] for fixture in FIXTURES.values()])
        used |= {fixture["reply"]["code"] for fixture in FIXTURES.values() if "code" in fixture.get("reply", {})}
        used |= set(model.VIEW_ONLY) | set(PROBLEMS)
        source = "".join((ROOT / "quickshell/calendar" / name).read_text() for name in ("store.py", "helper.py", "goa.py"))
        used |= set(re.findall(r'(?:Refused|RequestError)\("(\w+)"', source)) | set(re.findall(r'"code": "(\w+)"', source))
        self.assertEqual(sorted(name for name in used if not re.search(rf'[`"]{name}[`"]', DOCUMENT)), [])


if __name__ == "__main__":
    unittest.main()
