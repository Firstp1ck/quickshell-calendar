"""CalDAV (RFC 4791), converted to the event shape of model.py. Nextcloud and most other calendar servers have it.

An event ID is the address of the event's file. A date of a series adds # and its RECURRENCE-ID.
"""
from base64 import b64encode
from contextlib import contextmanager
from functools import cached_property
import re
import sys
from urllib.parse import quote, unquote_to_bytes, urljoin, urlsplit
from xml.etree import ElementTree
from xml.sax.saxutils import escape
import ical
import model
import transport
from transport import ProviderError, expected_answer

DAV, CAL = "{DAV:}", "{urn:ietf:params:xml:ns:caldav}"
SAFE = "!$&'()*+,;=:@~"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
PORTS = {"http": 80, "https": 443}
REDIRECTS = 5
FILES_AT_ONCE = 50
ROOMS = ("ROOM", "RESOURCE")
WRITE = {DAV + "all", DAV + "write", DAV + "write-content"}
BROKEN = (AttributeError, LookupError, OverflowError, TypeError, ValueError)


class Transport(transport.Transport):
    """Requests with a user name and a password, which only the account's own server gets."""
    # Many of these servers are small.
    timeout = 30
    bad_certificate = "insecure"

    def __init__(self, access, slots=None, stop=None):
        super().__init__(None, access, slots, stop)

    @property
    def server(self):
        """The address of the account, which comes with the login."""
        return self.access.token().address

    @property
    def secure(self):
        return self.server.startswith("https:")

    def url(self, base, reference):
        """An address from an answer, always written in the same way."""
        parts, own = urlsplit(urljoin(base, reference.strip())), urlsplit(self.server)
        if parts.scheme == "http" and own.scheme == "https" and parts.hostname == own.hostname:
            # A server behind a proxy often does not know that it is reached over https.
            parts = parts._replace(scheme=own.scheme, netloc=own.netloc)
        path = "/".join(quote(unquote_to_bytes(part), safe=SAFE) for part in parts.path.split("/"))
        return parts._replace(netloc=parts.netloc.lower(), path=path or "/", query="", fragment="").geturl()

    def find(self, method, url, body, depth):
        """Ask for properties. Return the address that answered, and (address, status, properties) of each result."""
        headers = {"Content-Type": "application/xml; charset=utf-8", "Depth": str(depth)}
        for _ in range(REDIRECTS):
            try:
                status, reply_headers, answer = self._read(url, headers, method, body.encode(), (207, 301, 302, 303, 307, 308))
            except ProviderError as error:
                raise ProviderError("incomplete") if error.status == 507 else error from None
            if status == 207:
                return url, [(self.url(url, href), *rest) for href, *rest in _results(answer)]
            url = self.url(url, reply_headers["Location"])
        raise ProviderError("provider_error")

    def file(self, url):
        """The version and the content of a file."""
        _, headers, body = self._read(url)
        return _version(headers["ETag"]), body

    def put(self, url, data, condition):
        self._change(url, {"Content-Type": "text/calendar; charset=utf-8", **condition}, "PUT", data, (200, 201, 204))

    def delete(self, url, condition):
        self._change(url, condition, "DELETE", None, (200, 204))

    def _authorization(self, url, login):
        own, parts = urlsplit(login.address), urlsplit(url)
        if parts.scheme != "https" and parts.hostname not in LOCAL_HOSTS:
            raise ProviderError("insecure")
        # Apple keeps the calendars of one account on another host of its own.
        apple = parts.scheme == "https" and all(each.hostname.endswith(".icloud.com") for each in (own, parts))
        if _origin(parts) != _origin(own) and not apple:
            raise ProviderError("provider_error")
        return "Basic " + b64encode(f"{login.user}:{login.password}".encode()).decode()


class CalDav:
    checks_before_delete = True
    # A new event has a file name of our own, so a second request cannot make a second event.
    creates_once = True

    def __init__(self, transport):
        self.transport = transport

    def calendars(self):
        with expected_answer():
            found = {}
            for home in self._homes():
                _, results = self.transport.find("PROPFIND", home, _propfind(
                    "d:resourcetype", "d:displayname", "d:current-user-privilege-set", "c:supported-calendar-component-set"), 1)
                for url, _, properties in results:
                    if _holds_events(properties):
                        name = properties.get(DAV + "displayname")
                        found[url] = {"provider_calendar_id": url, "writable": _writable(properties), "main": False,
                                      "name": name.text if name is not None and name.text
                                      else unquote_to_bytes(url.rstrip("/").rpartition("/")[2]).decode(errors="replace")}
            return list(found.values())

    def events(self, calendar_id, first, end):
        """Every event that may touch the instants from `first` to `end`, with repeats as single dates."""
        limits = [model.instant(each) for each in (first, end)]
        inside = f'<c:time-range start="{limits[0]:%Y%m%dT%H%M%SZ}" end="{limits[1]:%Y%m%dT%H%M%SZ}"/>'
        found, broken = [], 0
        with expected_answer():
            for url, version, data in self._query(calendar_id, inside):
                try:
                    entry = ical.Entry(data)
                    found += [self._event(url, version, entry, each) for each in entry.dates(*limits)]
                except BROKEN:
                    # One file that nobody can read must not hide the others.
                    broken += 1
        if broken:
            print(f"{broken} calendar files could not be read", file=sys.stderr)
        return found

    def event(self, _calendar_id, event_id):
        """One event or one date of a series. None means it was deleted, or that a series took its place."""
        return self._read(event_id, False)

    def series(self, _calendar_id, event_id):
        """A series itself, or the single event that it was changed to. None means it was deleted."""
        return self._read(event_id, True)

    def _read(self, event_id, may_repeat):
        with expected_answer():
            url, _, key = event_id.partition("#")
            version, entry = self._entry(url)
            return None if entry.repeats and not (key or may_repeat) else self._one(url, version, entry, key)

    def default_reminders(self, _calendar_id):
        """These calendars have none."""
        return []

    def check_access(self, calendar_id):
        """Raise a ProviderError when the calendar cannot be read."""
        with expected_answer():
            _, results = self.transport.find("PROPFIND", calendar_id, _propfind("d:resourcetype"), 0)
            if not any(_holds_events(properties) for _, _, properties in results):
                raise ProviderError("no_access", 404)

    def created(self, calendar_id, create_id, _sent):
        """The event made with this ID, or None when there is none."""
        try:
            return self.series(calendar_id, _file(calendar_id, create_id))
        except ProviderError as error:
            if error.status not in (404, 410):
                raise
        with expected_answer():
            # Some servers give a new file a name of their own.
            same = f'<c:prop-filter name="UID"><c:text-match collation="i;octet">{escape(create_id)}</c:text-match></c:prop-filter>'
            for url, version, data in self._query(calendar_id, same):
                entry = ical.Entry(data)
                if entry.uid == create_id:
                    return self._one(url, version, entry, "")
        self.check_access(calendar_id)
        return None

    def create(self, calendar_id, create_id, wanted):
        self.transport.put(_file(calendar_id, create_id), ical.write(ical.new_entry(create_id, wanted).calendar), {"If-None-Match": "*"})
        return self._read_back(lambda: self.created(calendar_id, create_id, wanted))

    def update(self, calendar_id, event_id, version, wanted, _guests, series):
        """Change the `wanted` fields of exactly this version, and nothing else in the file."""
        url, entry, key = self._opened(event_id, version)
        with _possible():
            if series and entry.repeats:
                entry.change_series(wanted)
            else:
                entry.change(key or None, wanted)
            data = ical.write(entry.calendar)
        self.transport.put(url, data, {"If-Match": version})
        return self._read_back(lambda: self._read(event_id, series))

    def delete(self, _calendar_id, event_id, version, _guests):
        url, _, key = event_id.partition("#")
        if key:
            url, entry, _ = self._opened(event_id, version)
            with _possible():
                data = ical.write(entry.calendar) if entry.delete_date(key) else None
            if data:
                self.transport.put(url, data, {"If-Match": version})
                return
        self.transport.delete(url, {"If-Match": version})

    def _opened(self, event_id, version):
        """The file of an event for a change, when it still is this version."""
        url, _, key = event_id.partition("#")
        with expected_answer():
            current, entry = self._entry(url)
            if current != version:
                raise ProviderError("refused", 412)
            if not (entry.known if entry.master else key):
                raise ProviderError("refused")
        return url, entry, key

    @staticmethod
    def _read_back(read):
        """The event after a change that was made. Whatever goes wrong here must not look like a change that failed."""
        try:
            event = read()
        except Exception:
            event = None
        if event is None:
            raise ProviderError("provider_error")
        return event

    def _entry(self, url):
        version, data = self.transport.file(url)
        return version, ical.Entry(data)

    def _one(self, url, version, entry, key):
        if key:
            date = entry.date(key)
        elif entry.master.value("STATUS").upper() == "CANCELLED":
            date = None
        else:
            date = ical.Date(None, entry.master, *entry.span(entry.master))
        return date and self._event(url, version, entry, date)

    def _event(self, url, version, entry, date):
        component, start = date.component, date.start
        organizer = component.line("ORGANIZER")
        # Who organises an event with a mistake in that line is not known, so it is not ours to change.
        unclear = component.broken("ORGANIZER")
        own = not unclear and (organizer is None or _address(organizer.value) in self._own_addresses)
        guests = [each for each in component.all("ATTENDEE") if each.parameters.get("CUTYPE", "").upper() not in ROOMS
                  and not (organizer and _address(each.value) == _address(organizer.value))]
        if guests:
            guests = [each for each in guests if _address(each.value) not in self._own_addresses]
        return model.event(
            provider_event_id=f"{url}#{date.key}" if date.key else url, version=version, all_day=start.all_day,
            starts=start.stored(), ends=date.end.stored(), zone=start.name, title=component.text("SUMMARY"),
            location=component.text("LOCATION"), notes=component.text("DESCRIPTION"),
            series_id=url if date.key and entry.repeats else None,
            view_only="other_organizer" if not own else None if not entry.master or entry.known else "unknown_rule",
            guests=len(guests) + component.broken("ATTENDEE"), organizer=None if own or not organizer else organizer.parameters.get("CN") or _address(organizer.value),
            create_id=entry.uid or url, reminders=ical.reminders(component, start, date.end))

    def _query(self, calendar_id, condition):
        """The address, version and content of the files with an event that fits."""
        calendar, results = self.transport.find("REPORT", calendar_id, f'<c:calendar-query {NAMES}>{WANTED}<c:filter>'
            f'<c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">{condition}</c:comp-filter></c:comp-filter>'
            '</c:filter></c:calendar-query>', 1)
        without = []
        for url, status, properties in results:
            if status == 507:
                raise ProviderError("incomplete")
            if CAL + "calendar-data" in properties:
                yield url, *_content(properties)
            elif url != calendar and status not in (404, 410):
                without.append(url)
        for position in range(0, len(without), FILES_AT_ONCE):
            files = "".join(f"<d:href>{escape(urlsplit(each).path)}</d:href>" for each in without[position:position + FILES_AT_ONCE])
            _, results = self.transport.find("REPORT", calendar_id,
                                             f"<c:calendar-multiget {NAMES}>{WANTED}{files}</c:calendar-multiget>", 1)
            for url, status, properties in results:
                # A file can be deleted between the two requests.
                if status not in (404, 410):
                    yield url, *_content(properties)

    # Finding the calendars

    def _homes(self):
        """The folders with the calendars of the user, or the one calendar that the account has as its address."""
        url, properties, principal = self._start
        if _holds_events(properties):
            return [url]
        names = _addresses(properties, CAL + "calendar-home-set")
        if not names and principal:
            place, found = self._properties(self.transport.url(url, principal), "c:calendar-home-set")
            url, names = place, _addresses(found, CAL + "calendar-home-set")
        return [self.transport.url(url, each) for each in names] or [url]

    @cached_property
    def _start(self):
        """The first address that answers, its properties, and the address of the user there."""
        address, problem = self.transport.server, None
        for place in dict.fromkeys((self.transport.url(address, ""), self.transport.url(address, "/.well-known/caldav"))):
            try:
                url, properties = self._properties(place, "d:resourcetype", "d:current-user-principal", "c:calendar-home-set")
            except ProviderError as error:
                if error.status is None or not 400 <= error.status < 500 or error.status == 401:
                    raise
                problem = problem or error
                continue
            principal = next(iter(_addresses(properties, DAV + "current-user-principal")), None)
            if principal or _holds_events(properties) or CAL + "calendar-home-set" in properties:
                return url, properties, principal
        raise problem or ProviderError("no_access", 404)

    @cached_property
    def _own_addresses(self):
        """The mail addresses of the user, to tell own events from invitations."""
        user = self.transport.access.token().user
        found = {_address(user)} if "@" in user else set()
        with expected_answer():
            try:
                url, _, principal = self._start
                if principal:
                    place, properties = self._properties(self.transport.url(url, principal), "c:calendar-user-address-set")
                    found |= {_address(each) for each in _addresses(properties, CAL + "calendar-user-address-set")}
            except ProviderError as error:
                # A server without invitations does not know this property.
                if error.status is None or not 400 <= error.status < 500 or error.status == 401:
                    raise
        return found

    def _properties(self, url, *names):
        place, results = self.transport.find("PROPFIND", url, _propfind(*names), 0)
        return place, results[0][2]


NAMES = 'xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"'
WANTED = "<d:prop><d:getetag/><c:calendar-data/></d:prop>"


def _propfind(*names):
    return f"<d:propfind {NAMES}><d:prop>{''.join(f'<{name}/>' for name in names)}</d:prop></d:propfind>"


def _results(answer):
    """The address, status and found properties of each result in an answer."""
    if re.search(rb"<!DOCTYPE|<!ENTITY|\0", answer, re.IGNORECASE):
        raise ValueError("unexpected XML")
    try:
        results = ElementTree.fromstring(answer).findall(DAV + "response")
    except ElementTree.ParseError:
        raise ValueError("not XML") from None
    for each in results:
        properties = {found.tag: found for part in each.findall(DAV + "propstat") if _status(part) == 200
                      for found in part.find(DAV + "prop")}
        yield each.find(DAV + "href").text, _status(each), properties


def _status(element):
    status = element.find(DAV + "status")
    return 200 if status is None else int(status.text.split()[1])


def _content(properties):
    return _version(properties[DAV + "getetag"].text), (properties[CAL + "calendar-data"].text or "").encode()


def _version(tag):
    """A version for If-Match. Compression on the way marks a tag as weak, which would never match."""
    tag = tag.strip().removeprefix("W/")
    if not tag:
        raise ValueError("no version")
    return tag


def _addresses(properties, name):
    return [each.text for each in properties[name].iter(DAV + "href") if each.text] if name in properties else []


def _holds_events(properties):
    kind, parts = properties.get(DAV + "resourcetype"), properties.get(CAL + "supported-calendar-component-set")
    if kind is None or kind.find(CAL + "calendar") is None:
        return False
    return parts is None or "VEVENT" in [each.get("name", "").upper() for each in parts]


def _writable(properties):
    allowed = properties.get(DAV + "current-user-privilege-set")
    # A server without access rights says nothing, and refuses a change if it has to.
    return allowed is None or bool(WRITE & {each.tag for each in allowed.iter()})


def _file(calendar_id, create_id):
    return f"{calendar_id.rstrip('/')}/{create_id}.ics"


def _address(value):
    return value.strip().lower().removeprefix("mailto:")


def _origin(parts):
    return parts.scheme, parts.hostname, parts.port or PORTS.get(parts.scheme)


@contextmanager
def _possible():
    """Turn an edit that the file does not allow into a refusal. Nothing was sent yet."""
    try:
        yield
    except BROKEN:
        raise ProviderError("refused") from None
