"""Drive test / secure erase checks on pretend drives: a genuine one, a counterfeit that wraps
around after its real capacity, one with unreadable areas.   python tools/surface_unit.py"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dw_image  # noqa: E402
import dw_surface as sf  # noqa: E402

fails = 0
MiB = 2**20


def check(cond, what):
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    fails += 0 if cond else 1


class Dev:
    """`real` bytes of storage presented as `size`: offsets beyond wrap around (how fake sticks behave)."""

    def __init__(self, size, real=None, bad=()):
        self.size, self.real, self.bad = size, real or size, bad
        self.data = bytearray(self.real)

    def read(self, off, n):
        if any(off < b + l and b < off + n for b, l in self.bad):
            raise OSError(5, "Input/output error")
        return bytes(self.data[(off + i) % self.real] for i in range(0)) or b"".join(
            bytes(self.data[(off + k) % self.real:(off + k) % self.real + min(n - k, self.real - (off + k) % self.real)])
            for k in self._steps(off, n))

    def _steps(self, off, n):
        k = 0
        while k < n:
            yield k
            k += min(n - k, self.real - (off + k) % self.real)

    def write_aligned(self, off, mv):
        b = bytes(mv)
        for k in self._steps(off, len(b)):
            p = (off + k) % self.real
            m = min(len(b) - k, self.real - p)
            self.data[p:p + m] = b[k:k + m]
        return len(b)

    def flush(self): pass
    def rescan(self): pass
    def close(self): pass


class Helper:
    cancel_event = threading.Event()

    def __init__(self, disk):
        self.disk = disk

    def find_disk(self, _id): return self.disk
    def log_cmd(self, rid): return lambda *a, **k: None
    def note(self, rid, msg): pass
    def progress(self, rid, **kw): pass
    def check_cancel(self): pass


def run(dev, verb, **args):
    disk = {"id": "d", "name": "Disk 9", "model": "Test", "size": dev.size, "logicalSector": 512, "partitions": [], "path": "x", "number": 9}
    dw_image._open_disk_for_write = lambda helper, d, log, clean=False: dev
    dw_image._open_disk_for_read = lambda helper, d: dev
    dw_image._post_write = lambda d, log: None
    return getattr(sf, verb)(Helper(disk), 1, {"disk": "d", **args})


r = run(Dev(24 * MiB), "surface_fill", pattern="test")
check(r["verified"] is True and r["written"] == 24 * MiB, "genuine drive: capacity test passes")
r = run(Dev(24 * MiB, real=9 * MiB), "surface_fill", pattern="test")
check(r["verified"] is False and r["goodBytes"] == 9 * MiB, f"counterfeit (9 MiB posing as 24): caught, real capacity measured as {r['goodBytes'] / MiB:.0f} MiB")
d = Dev(12 * MiB)
d.data[:] = os.urandom(12 * MiB)
r = run(d, "surface_fill", pattern="zeros")
check(r["verified"] is True and not any(d.data), "secure erase with zeros: every byte is zero, confirmed")
d = Dev(12 * MiB)
r = run(d, "surface_fill", pattern="random")
check(r["verified"] is True and len(set(d.data[:4096])) > 100, "secure erase with random data: confirmed by read-back")
r = run(Dev(12 * MiB, real=5 * MiB), "surface_fill", pattern="random")
check(r["verified"] is False, "random erase on a drive that loses data: reported")
r = run(Dev(16 * MiB), "surface_scan")
check(r["badRanges"] == 0 and r["size"] == 16 * MiB, "read test on a good drive: no unreadable areas")
r = run(Dev(16 * MiB, bad=[(5 * MiB + 70000, 3000), (11 * MiB, 200000)]), "surface_scan")
check(r["badRanges"] == 2 and r["bad"][0] == [5 * MiB + 65536, 65536] and r["badBytes"] == 65536 + 4 * 65536,
      f"read test finds both bad areas, narrowed to 64 KiB ({r['bad']})")
try:
    sysdisk = {"id": "s", "name": "Disk 0", "model": "System", "size": 8 * MiB, "system": True, "partitions": []}
    sf.surface_fill(Helper(sysdisk), 1, {"disk": "s", "pattern": "zeros"})
    check(False, "the drive that runs the operating system is never erased")
except RuntimeError as e:
    check("operating system" in str(e), "the drive that runs the operating system is never erased")
print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
