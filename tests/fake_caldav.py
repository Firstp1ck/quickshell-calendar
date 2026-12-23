"""A small CalDAV server for tests: one user with calendars whose files stay as they were sent.

A query returns every file of the calendar, which a server may do only in a test, so that no rule is worked out here.
"""
from base64 import b64encode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import threading
from urllib.parse import unquote
from xml.sax.saxutils import escape, unescape

USER, PASSWORD = "anna", "marker-pass: wörd"
EVENTS = '<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>'
TASKS = EVENTS.replace("VEVENT", "VTODO")


def ics(*lines, zone=""):
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Test//EN", *zone.split(), "BEGIN:VEVENT", *lines, "END:VEVENT",
                        "END:VCALENDAR", ""])


class FakeCalDav:
    """`requests` holds (method, path, headers, body). `answers` gives a (status, headers, body) for the next request of a method."""

    def __init__(self):
        self.lock = threading.Lock()
        self.password = PASSWORD
        self.calendars, self.files, self.requests, self.answers = {}, {}, [], {}
        self.with_data = True
        self.number = 0
        self.add_calendar("home", "Home")

    def __enter__(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                with fake.lock:
                    fake.requests.append((self.command, self.path, dict(self.headers), body))
                    status, headers, reply = fake.reply(self.command, unquote(self.path), self.headers, body)
                self.send_response(status)
                for name, value in {"Content-Length": len(reply.encode()), **headers}.items():
                    self.send_header(name, str(value))
                self.end_headers()
                self.wfile.write(reply.encode())
            do_GET = do_PUT = do_DELETE = do_PROPFIND = do_REPORT = answer
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()

    def add_calendar(self, name, title, writable=True, kinds=EVENTS):
        self.calendars[f"/dav/cal/anna/{name}/"] = title, writable, kinds

    def put(self, path, text):
        self.number += 1
        self.files[path] = f'"{self.number}"', text

    def add(self, name, text, calendar="home"):
        self.put(f"/dav/cal/anna/{calendar}/{name}.ics", text)

    def text(self, name, calendar="home"):
        return self.files[f"/dav/cal/anna/{calendar}/{name}.ics"][1]

    def methods(self):
        return [method for method, *_ in self.requests]

    def reply(self, method, path, headers, body):
        if headers["Authorization"] != "Basic " + b64encode(f"{USER}:{self.password}".encode()).decode():
            return 401, {}, ""
        if method in self.answers:
            return self.answers.pop(method)
        if method == "GET":
            return (200, {"ETag": self.files[path][0]}, self.files[path][1]) if path in self.files else (404, {}, "")
        if method in ("PUT", "DELETE"):
            return self.change(method, path, headers, body)
        found = self.report(path, body) if method == "REPORT" else self.properties(path, headers["Depth"])
        if found is None:
            return 404, {}, ""
        return 207, {}, f'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">{found}</d:multistatus>'

    def change(self, method, path, headers, body):
        version = self.files.get(path, (None,))[0]
        if headers["If-None-Match"] and version or headers["If-Match"] and headers["If-Match"] != version:
            return 412, {}, ""
        if method == "PUT":
            self.put(path, body)
        elif not version:
            return 404, {}, ""
        else:
            del self.files[path]
        return 204, {}, ""

    def properties(self, path, depth):
        if path == "/.well-known/caldav":
            return None
        if path == "/dav/":
            return _response(path, "<d:current-user-principal><d:href>/dav/users/anna/</d:href></d:current-user-principal>")
        if path == "/dav/users/anna/":
            return _response(path, "<c:calendar-home-set><d:href>/dav/cal/anna/</d:href></c:calendar-home-set><c:calendar-user-address-set>"
                                   "<d:href>mailto:Anna@example.com</d:href><d:href>/dav/users/anna/</d:href></c:calendar-user-address-set>")
        if path == "/dav/cal/anna/":
            children = "".join(self.properties(each, "0") for each in self.calendars) if depth == "1" else ""
            return _response(path, "<d:resourcetype><d:collection/></d:resourcetype>") + children
        if path not in self.calendars:
            return None
        title, writable, kinds = self.calendars[path]
        rights = "<d:privilege><d:read/></d:privilege>" + "<d:privilege><d:write-content/></d:privilege>" * writable
        return _response(path, f"<d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>{escape(title)}</d:displayname>"
                               f"<d:current-user-privilege-set>{rights}</d:current-user-privilege-set>{kinds}")

    def report(self, path, body):
        if path not in self.calendars:
            return None
        chosen = [unquote(unescape(each)) for each in re.findall("<d:href>(.*?)</d:href>", body)]
        uid = re.search('name="UID"><c:text-match[^>]*>(.*?)<', body)
        found = ""
        for place, (version, text) in self.files.items():
            if not place.startswith(path) or chosen and place not in chosen or uid and f"UID:{uid[1]}\r\n" not in text:
                continue
            data = f"<c:calendar-data>{escape(text)}</c:calendar-data>" if self.with_data or chosen else ""
            found += _response(place, f"<d:getetag>{version}</d:getetag>{data}")
        return found


def _response(path, properties):
    return (f"<d:response><d:href>{escape(path)}</d:href><d:propstat><d:prop>{properties}</d:prop><d:status>HTTP/1.1 200 OK</d:status>"
            "</d:propstat></d:response>")
