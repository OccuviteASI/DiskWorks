"""The local server only answers DiskWorks' own page and local tools, never another web site
(cross-site requests, DNS rebinding).   python tools/server_unit.py"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import diskworks  # noqa: E402

fails = 0


class Srv:
    server_address = ("127.0.0.1", 8850)


class App:
    def info(self, m):
        pass


def refused(headers: dict, path="/api/status", cmd="GET") -> bool:
    h = diskworks.Handler.__new__(diskworks.Handler)
    h.server, h.app, h.headers, h.path, h.command = Srv(), App(), headers, path, cmd
    h.wfile = io.BytesIO()
    h.send_response = lambda *a: None
    h.send_header = lambda *a: None
    h.end_headers = lambda: None
    return h._refuse_foreign()


def check(cond, what):
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    fails += 0 if cond else 1


check(not refused({"Host": "127.0.0.1:8850"}), "a local tool (no Origin) is answered")
check(not refused({"Host": "127.0.0.1:8850", "Origin": "http://127.0.0.1:8850", "Sec-Fetch-Site": "same-origin"}, cmd="POST"), "DiskWorks' own page is answered")
check(not refused({"Host": "localhost:8850", "Sec-Fetch-Site": "none"}), "opening the page by hand is answered")
check(refused({"Host": "127.0.0.1:8850", "Origin": "https://evil.example"}, "/api/backup/destroy", "POST"), "another web site's POST is refused")
check(refused({"Host": "127.0.0.1:8850", "Sec-Fetch-Site": "cross-site"}), "another web site's GET is refused")
check(refused({"Host": "127.0.0.1:8850", "Origin": "null"}, cmd="POST"), "a sandboxed page is refused")
check(refused({"Host": "127.0.0.1:8850", "Origin": "http://127.0.0.1:9999"}, cmd="POST"), "a page served from another local port is refused")
check(refused({"Host": "attacker.example:8850"}), "a foreign Host name (DNS rebinding) is refused")
check(refused({}), "no Host at all is refused")
print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
