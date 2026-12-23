"""Sending the edits of one account from the outbox to its provider.

The caller holds the send lock from the claim of an edit until its result is stored. The fields being sent are
stored before the request leaves. When its answer is lost, the provider is asked first, and nothing is sent twice.
"""
import sys
from hostenv import CertificateError
import model
from transport import ProviderError, Stopped, not_applied

MESSAGES = {
    "offline": "There is no connection. The change is sent later.",
    "provider_error": "The provider had a problem. The change is sent later.",
    "refused": "The provider refused this change.",
    "no_access": "The provider does not allow this change, or the calendar is no longer shared with you.",
    # Stored as `unclear`.
    "deleted": "This new event was saved and then deleted elsewhere. Discard it, or enter it again as a new event.",
    "unclear": "It is not clear whether the provider has this change. Look at the event in the browser before you send it again.",
}
TEMPORARY = ("offline", "provider_error", "sign_in_needed", "insecure")
# These say nothing about the edit, and every other edit of the account would end the same way.
ACCOUNT_PROBLEMS = ("sign_in_needed", "offline", "insecure", "no_certificates")


class Replaced(RuntimeError):
    """GOA now has another account under the ID of this one. The next pass stores that as a new account."""


class Sender:
    def __init__(self, store, lock, provider):
        self.store = store
        self.lock = lock
        self.provider = provider

    def send(self, operation_id):
        """Send one waiting edit and store its result. Return a problem code when it is still waiting, or None."""
        entry = self.store.claim(operation_id, self.lock)
        if entry is None:
            return None
        try:
            if entry["sent"] is not None:
                entry = self._check(entry, entry["send_again"])
            for _ in range(2):
                if entry:
                    entry = self._attempt(entry)
            if entry:
                # The version moved twice in a moment, without a change that the user could see.
                raise ProviderError("provider_error", 412)
            return None
        except (Stopped, Replaced):
            self.store.try_later(operation_id, self.lock, None, None)
            raise
        except CertificateError:
            self.store.try_later(operation_id, self.lock, None, None)
            return "no_certificates"
        except ProviderError as error:
            print(f"sending {operation_id} failed: {error}", file=sys.stderr)
            return self._not_settled(entry, error.code)
        except Exception as error:
            # The text may hold event data, so only the type is logged.
            print(f"sending {operation_id} failed: {type(error).__name__}", file=sys.stderr)
            return self._not_settled(entry, "unclear")

    def _not_settled(self, entry, code):
        """Keep the edit. An earlier request stays noted, so that its result is looked up before the next one."""
        operation_id = entry["operation_id"]
        code = "provider_error" if code == "incomplete" else code
        if code in TEMPORARY:
            message = MESSAGES.get(code)
            self.store.try_later(operation_id, self.lock, code if message else None, message)
            return code
        self.store.fail(operation_id, self.lock, "unclear" if code == "deleted" else code, MESSAGES[code], unclear=True)
        return None

    def _attempt(self, entry):
        """Send an edit. Return None when it is settled, or the entry when it has to be sent once more."""
        operation_id, place, base = entry["operation_id"], entry["provider_calendar_id"], entry["base"]
        if entry["operation"] == "delete" and self.provider.checks_before_delete:
            found = self._find(entry)
            if found is None or not self._unchanged(entry, self._with_reminders(entry, found)):
                return self._changed(entry, found)
        checked, entry = entry, self.store.record_sent(operation_id, self.lock, entry)
        if entry is None:
            # The account became inactive since the claim.
            self.store.try_later(operation_id, self.lock, None, None)
            return None
        if entry["then_delete"]:
            # The user deleted the new event before it was sent once more.
            raise ProviderError("provider_error")
        if entry["operation"] != checked["operation"]:
            return entry
        repeated = checked["sent"] is not None
        if base and model.protection(base, entry["sent"]):
            self._changed(entry, base)
            return None
        try:
            if entry["operation"] == "create":
                event = self.provider.create(place, entry["create_id"], entry["sent"])
            elif entry["operation"] == "update":
                event = self.provider.update(place, entry["provider_event_id"], entry["base_version"], entry["sent"],
                                             base["guests"], entry["scope"] == "series")
            else:
                event = self.provider.delete(place, entry["provider_event_id"], entry["base_version"], base["guests"])
        except (Stopped, Replaced):
            if not repeated:
                self.store.not_applied(operation_id, self.lock)
            raise
        except ProviderError as error:
            # Ask at once what became of it. A request that arrives later still finds the ID or version used up.
            if not not_applied(error) or error.status in (404, 409, 410, 412):
                entry = self._check(entry, True)
                if entry and repeated:
                    # Either request may still arrive, so a third one is left to a later pass or the user.
                    raise ProviderError("provider_error")
                return entry
            return self._refused(entry, error, repeated)
        self._finish(entry, event)
        return None

    def _refused(self, entry, error, repeated):
        """The provider answered that nothing was changed. That says nothing about an earlier request."""
        if error.code in TEMPORARY:
            if not repeated:
                self.store.not_applied(entry["operation_id"], self.lock)
            raise error
        self.store.fail(entry["operation_id"], self.lock, error.code, MESSAGES[error.code], unclear=repeated)
        return None

    def _finish(self, entry, event):
        if event:
            try:
                event = self._with_reminders(entry, event)
            except (CertificateError, ProviderError, Replaced, Stopped):
                # The change is made. The store has the event read again for its reminders.
                pass
        self.store.finish(entry["operation_id"], self.lock, event)

    def _check(self, entry, may_repeat):
        """Compare the entry with what the provider has now, after a request without a clear answer or with an old version.

        `may_repeat` says whether a create that is not found may be sent again at a provider that could then make a
        second event. That is right after the request, or when the user wants it.
        Return the entry when it has to be sent (again), or None when it is settled.
        """
        operation_id = entry["operation_id"]
        if entry["operation"] == "create":
            asked_at = model.now()
            try:
                found = self.provider.created(entry["provider_calendar_id"], entry["create_id"], entry["sent"])
            except ProviderError as error:
                if error.code != "deleted" or not entry["then_delete"]:
                    raise
                # It was deleted elsewhere, which is what the user wants by now.
                return self.store.not_applied(operation_id, self.lock)
            if found:
                self._finish(entry, found)
                return None
            entry = self.store.not_found(operation_id, self.lock, asked_at)
            if entry and entry["then_delete"]:
                raise ProviderError("provider_error")
            if entry and not (may_repeat or self.provider.creates_once):
                raise ProviderError("unclear")
            return entry
        found = self._find(entry)
        if found is None:
            return self._changed(entry, None)
        if entry["operation"] == "update" and _applied(entry["sent"], found):
            self._finish(entry, found)
            return None
        found = self._with_reminders(entry, found)
        if self._unchanged(entry, found):
            return self.store.not_applied(operation_id, self.lock, found)
        return self._changed(entry, found)

    def _changed(self, entry, found):
        """The event is another one now, or gone. The store finishes the delete of an event that is gone."""
        self.store.conflict(entry["operation_id"], self.lock, found)

    def _find(self, entry):
        """The event as it is now. None means that it was deleted, not that access to the calendar was lost.

        An event that repeats by now counts as deleted, because an edit of it would change dates that the user never saw.
        """
        place = entry["provider_calendar_id"]
        try:
            return (self.provider.series if entry["scope"] == "series" else self.provider.event)(place, entry["provider_event_id"])
        except ProviderError as error:
            if error.status not in (404, 410):
                raise
            self.provider.check_access(place)
            return None

    def _with_reminders(self, entry, event):
        """Fill in the calendar's default reminders, which an answer about one event does not have."""
        if event["reminders"] is not None:
            return event
        return {**event, "reminders": self.provider.default_reminders(entry["provider_calendar_id"])}

    @staticmethod
    def _unchanged(entry, found):
        """Whether the event still has everything the user saw, so that at most its version moved."""
        base, wanted = entry["base"], entry["wanted"] or {}
        if model.protection(found, wanted):
            return False
        return found["version"] == entry["base_version"] \
            or all(found[name] == base[name] for name in (*model.TEXTS, "all_day", "starts", "ends")) \
            and (found["reminders"] == base["reminders"] or base["reminders"] is None and "reminders" not in wanted) \
            and (base["guests"] > 0 or found["guests"] == 0)


def _applied(sent, found):
    """Whether the event has every field that was sent. Providers trim texts and change line breaks."""
    plain = lambda text: "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").split("\n")).strip()
    return all(plain(sent[name]) == plain(found[name]) if name in model.TEXTS else sent[name] == found[name]
               for name in sent if name != "zone")
