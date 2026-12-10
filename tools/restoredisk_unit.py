"""0.9.4 checks.   python tools/restoredisk_unit.py
1. A backup's drive image written straight onto a pretend drive (and into a pretend partition) from
   a local stream: complete, verified, neighbours untouched; a stream that stops early is an error
   and leaves no half-written start; other addresses are refused.
2. Encryption status in words, from what each system reports."""
import http.server
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dw_image  # noqa: E402
import dw_inventory as di  # noqa: E402

fails = 0
MiB = 2**20
TOKEN = "ab" * 24


def check(cond, what):
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    fails += 0 if cond else 1


class Dev:
    def __init__(self, size):
        self.size = size
        self.data = bytearray(os.urandom(size))

    def read(self, off, n): return bytes(self.data[off:off + n])

    def write_aligned(self, off, mv):
        b = bytes(mv)
        self.data[off:off + len(b)] = b
        return len(b)

    def flush(self): pass
    def rescan(self): pass
    def close(self): pass


class Helper:
    cancel_event = threading.Event()

    def __init__(self, disk): self.disk = disk
    def find_disk(self, _id): return self.disk
    def log_cmd(self, rid): return lambda *a, **k: None
    def note(self, rid, msg): pass
    def progress(self, rid, **kw): pass
    def event(self, *a, **k): pass
    def check_cancel(self): pass


IMAGE = os.urandom(9 * MiB + 512 * 3)
SERVE = {"data": IMAGE, "claim": len(IMAGE)}


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/api/backup/imagestream?t=" + TOKEN:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(SERVE["claim"]))
        self.end_headers()
        try:
            self.wfile.write(SERVE["data"])
        except OSError:
            pass                      # the writer refused before reading (a test below)
        self.close_connection = True

    def log_message(self, *a): pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}/api/backup/imagestream?t={TOKEN}"


def write(dev, parts=(), **args):
    disk = {"id": "d", "name": "Disk 9", "model": "Test", "size": dev.size, "logicalSector": 512, "partitions": list(parts), "path": "x", "number": 9}
    dw_image._open_disk_for_write = lambda helper, d, log, clean=False: dev
    dw_image._post_write = lambda d, log: None
    return dw_image.image_write(Helper(disk), 1, {"disk": "d", "stream": {"url": URL, "size": SERVE["claim"], "name": "test"}, **args})


d = Dev(16 * MiB)
tail = bytes(d.data[len(IMAGE):])
r = write(d)
check(r["written"] == len(IMAGE) and r["verified"] is True and bytes(d.data[:len(IMAGE)]) == IMAGE and bytes(d.data[len(IMAGE):]) == tail,
      "a whole-drive image from a backup lands on the drive, verified; the rest of the drive is untouched")

d = Dev(32 * MiB)
before = bytes(d.data)
part = {"id": "p2", "number": 2, "start": 8 * MiB, "size": 12 * MiB}
r = write(d, parts=[{"id": "p1", "number": 1, "start": MiB, "size": 7 * MiB}, part], part="p2")
check(r["verified"] is True and bytes(d.data[8 * MiB:8 * MiB + len(IMAGE)]) == IMAGE and bytes(d.data[:8 * MiB]) == before[:8 * MiB]
      and bytes(d.data[20 * MiB:]) == before[20 * MiB:], "a partition image goes into the chosen partition only; its neighbours are untouched")

try:
    write(Dev(32 * MiB), parts=[{"id": "p1", "number": 1, "start": MiB, "size": 4 * MiB}], part="p1")
    check(False, "a partition smaller than the image is refused")
except RuntimeError as e:
    check("larger" in str(e), "a partition smaller than the image is refused")

SERVE["data"] = IMAGE[:5 * MiB]            # the backup becomes unreadable part-way
d = Dev(16 * MiB)
try:
    write(d)
    check(False, "a stream that stops early is an error")
except RuntimeError as e:
    check("incomplete" in str(e) and not any(d.data[:4096]), "a stream that stops early is an error, and the drive's start is blanked so it is not mistaken for a good copy")
SERVE["data"] = IMAGE

for bad in ("http://example.com/api/backup/imagestream?t=" + TOKEN, f"http://127.0.0.1:{srv.server_address[1]}/api/status",
            "file:///etc/hostname", f"http://127.0.0.1.evil.test:80/api/backup/imagestream?t={TOKEN}"):
    try:
        dw_image.UrlStream(bad, 10)
        check(False, f"refused: {bad[:40]}")
    except RuntimeError:
        check(True, f"only the app's own stream address is read ({bad[:38]}… refused)")

# ---- encryption status ---------------------------------------------------------------------------
E = di.encryption_of
check(E({"fs": "ntfs"}, 1) == {"kind": "BitLocker", "state": "on"} and E({"fs": "ntfs"}, 2)["state"] == "off"
      and E({"fs": None}, 6)["state"] == "locked" and E({"fs": "ntfs"}, 3)["state"] == "encrypting" and E({"fs": "ntfs"}, 5)["state"] == "suspended",
      "Windows without administrator rights: on / off / locked / encrypting / suspended from the shell's value")
check(E({"fs": "ntfs"}, 0) is None and E({"fs": "ntfs"}) is None, "nothing is claimed when the system does not say")
check(E({"bitlocker": {"protection": "On", "lock": "Unlocked", "percent": 100.0, "conversion": "Fully Encrypted"}}) == {"kind": "BitLocker", "state": "on", "percent": 100.0},
      "manage-bde: fully encrypted and protected = on")
check(E({"bitlocker": {"protection": "Off", "lock": "Unlocked", "percent": 0.0, "conversion": "Fully Decrypted"}})["state"] == "off", "manage-bde: fully decrypted = not encrypted")
check(E({"bitlocker": {"protection": "Off", "lock": "Unlocked", "percent": 100.0, "conversion": "Fully Encrypted"}})["state"] == "suspended", "manage-bde: encrypted but protection off = suspended")
check(E({"bitlocker": {"protection": "Off", "lock": "Unlocked", "percent": 41.0, "conversion": "Encryption in Progress"}})["state"] == "encrypting", "manage-bde: encryption in progress")
check(E({"bitlocker": {"protection": "Off", "lock": "Locked"}})["state"] == "locked", "manage-bde: locked")
check(E({"bitlocker": {}, "fs": "ntfs"}, 1)["state"] == "on", "manage-bde output in another language (nothing recognised): the shell's value is used instead")
check(E({"fs": "luks"}) == {"kind": "LUKS", "state": "locked"} and E({"fs": "luks", "holders": ["dm-0"]})["state"] == "unlocked", "Linux: a LUKS container, locked or opened")
check(E({"fs": "bitlocker"}) == {"kind": "BitLocker", "state": "locked"}, "a BitLocker volume seen from Linux or macOS")
check(E({"fs": "apfs", "fileVault": True}) == {"kind": "FileVault", "state": "on"} and E({"fs": "apfs", "fileVault": False})["state"] == "off", "macOS: FileVault on / off")
disk = {"id": "d", "name": "x", "size": 100 * MiB, "table": "gpt", "logicalSector": 512,
        "partitions": [{"id": "p", "number": 1, "start": MiB, "size": 50 * MiB, "fs": "luks", "flags": {}, "holders": []}]}
di.apply_protection(disk)
check(disk["partitions"][0].get("encryption") == {"kind": "LUKS", "state": "locked"}, "the inventory carries it for every partition")
srv.shutdown()
print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
