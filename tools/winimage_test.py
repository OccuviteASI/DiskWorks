"""Windows, administrator (the build machine): writing an image over a used disk, for real (0.9.6).
A virtual disk with an old NTFS partition and drive letter gets an image written through the real
image_write: the old partitions are removed first, the image lands and verifies, and a partition
Windows cannot read does not keep a drive letter (the letter is what makes Windows ask to format).
    python tools/winimage_test.py"""
import os
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dw_image  # noqa: E402
import dw_win  # noqa: E402

fails = 0
MiB = 2**20
vhd = os.path.join(os.path.realpath(tempfile.gettempdir()), f"dwimg-{os.getpid()}.vhd")
img = os.path.join(os.path.realpath(tempfile.gettempdir()), f"dwimg-{os.getpid()}.img")


def check(cond, what):
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


def ps(script):
    code, out, err = dw_win.run_powershell(script, timeout=120)
    return out.strip()


class Helper:
    cancel_event = threading.Event()

    def __init__(self, disk): self.disk = disk
    def find_disk(self, _id): return self.disk
    def log_cmd(self, rid): return lambda *a, **k: None
    def note(self, rid, msg): pass
    def progress(self, rid, **kw): pass
    def event(self, *a, **k): pass
    def check_cancel(self): pass


def letters(n):
    return sorted(x for x in ps(f"Get-Partition -DiskNumber {n} -ErrorAction SilentlyContinue | ForEach-Object {{ $_.DriveLetter }}").split() if x.strip("\0"))


def mbr(parts):
    b = bytearray(512)
    for i, (t, s, c) in enumerate(parts):
        b[446 + 16 * i:446 + 16 * (i + 1)] = struct.pack("<B3sB3sII", 0, b"\xfe\xff\xff", t, b"\xfe\xff\xff", s, c)
    b[510:512] = b"\x55\xaa"
    return bytes(b)


code, out = dw_win.run_diskpart([f'create vdisk file="{vhd}" maximum=300 type=expandable', f'select vdisk file="{vhd}"', "attach vdisk"])
time.sleep(2)
n = int(ps("Get-Disk | Where-Object { $_.Location -like '*" + os.path.basename(vhd) + "' } | ForEach-Object { $_.Number }").splitlines()[-1])
try:
    dw_win.run_diskpart([f"select disk {n}", "convert mbr", "create partition primary size=100", "format fs=ntfs quick", "assign",
                         "create partition primary size=100", "format fs=fat32 quick", "assign"])
    time.sleep(2)
    before = letters(n)
    check(len(before) == 2, f"the disk starts with two formatted partitions with drive letters ({before})")

    # an image like a Linux installer: one partition of a type Windows gives a letter to but cannot read
    data = bytearray(os.urandom(24 * MiB))
    data[:512] = mbr([(0x07, 2048, 40000)])
    with open(img, "wb") as f:
        f.write(data)
    size = int(ps(f"(Get-Disk -Number {n}).Size"))
    disk = {"id": "d", "name": f"Disk {n}", "model": "Virtual", "size": size, "logicalSector": 512, "partitions": [], "path": rf"\\.\PhysicalDrive{n}", "number": n}
    r = dw_image.image_write(Helper(disk), 1, {"disk": "d", "path": img, "verify": True})
    check(r["written"] == len(data) and r["verified"] is True, f"the image is written over the used disk and verified ({r['written']:,} bytes)")
    time.sleep(1)
    parts = ps(f"Get-Partition -DiskNumber {n} | ForEach-Object {{ \"$($_.PartitionNumber):$($_.Size)\" }}").split()
    check(len(parts) == 1, f"only the image's partition is on the disk now ({parts})")
    after = letters(n)
    check(after == [], f"the partition Windows cannot read has no drive letter, so nothing asks to format it ({after})")

    # an image Windows can read keeps its letter
    dw_win.run_diskpart([f"select disk {n}", "clean", "convert mbr", "create partition primary size=60", "format fs=fat32 quick", "assign"])
    time.sleep(2)
    d = dw_win.RawDevice(rf"\\.\PhysicalDrive{n}", write=False)
    good = d.read(0, 70 * MiB)
    d.close()
    with open(img, "wb") as f:
        f.write(good)
    dw_win.run_diskpart([f"select disk {n}", "clean"])
    r = dw_image.image_write(Helper(disk), 1, {"disk": "d", "path": img, "verify": True})
    time.sleep(1)
    after = letters(n)
    check(r["verified"] is True and len(after) == 1, f"an image Windows can read keeps its drive letter ({after})")

    check(dw_win.clean_disk(n) and ps(f"(Get-Partition -DiskNumber {n} -ErrorAction SilentlyContinue | Measure-Object).Count") in ("0", ""), "clean_disk leaves no partition")
    # AutoPlay: off while a drive is rewritten, afterwards exactly as the user had it
    import dw_autoplay as ap
    sd = tempfile.mkdtemp(prefix="dwap-")
    K1, N1 = ap.VALUES[0][0], ap.VALUES[0][1]
    K2, N2 = ap.VALUES[1][0], ap.VALUES[1][1]
    orig = (ap._read(K1, N1), ap._read(K2, N2))
    ap._write(K1, N1, 0); ap._write(K2, N2, None)             # a user with AutoPlay on and no policy
    ap.suppress(sd)
    check(ap._read(K1, N1) == 1 and ap._read(K2, N2) == 0xFF and os.path.exists(ap._file(sd)), "while a drive is rewritten, AutoPlay is off and the old settings are saved first")
    ap.suppress(sd); ap.release(sd, delay=0)
    check(ap._read(K1, N1) == 1, "two jobs at once: still off until the last one ends")
    ap.release(sd, delay=0)
    check(ap._read(K1, N1) == 0 and ap._read(K2, N2) is None and not os.path.exists(ap._file(sd)), "afterwards the settings are exactly as before (on; no policy value)")
    ap._write(K1, N1, 1); ap._write(K2, N2, 0x91)             # a user who had AutoPlay off and a policy of their own
    ap.suppress(sd); ap.release(sd, delay=0)
    check(ap._read(K1, N1) == 1 and ap._read(K2, N2) == 0x91, "a user's own 'off' and own policy value are kept too")
    ap._write(K1, N1, 0); ap._write(K2, N2, None)
    ap.suppress(sd)
    ap._holders = 0                                           # DiskWorks is killed here; a new one starts
    check(ap.recover(sd) and ap._read(K1, N1) == 0 and ap._read(K2, N2) is None, "killed mid-job: the next start puts the settings back")
    check(ap.recover(sd) is False, "and does nothing when there is nothing to put back")
    ap._write(K1, N1, orig[0]); ap._write(K2, N2, orig[1])

    t = dw_win.write_error_text(r"\\.\PhysicalDrive1", 0, 1)
    check("PhysicalDrive1" in t and "Windows error 1" in t and "another stick" in t, f"error 1 is explained: {t[:120]}…")
finally:
    dw_win.run_diskpart([f'select vdisk file="{vhd}"', "detach vdisk"])
    for p in (vhd, img):
        try:
            os.remove(p)
        except OSError:
            pass
print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
