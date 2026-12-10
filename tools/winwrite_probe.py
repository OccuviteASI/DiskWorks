"""Windows only, administrator: what does Windows answer when DiskWorks writes an image over a disk
that was used before? A virtual disk is put into several states, then written the way image_write
does (open, lock + dismount its volumes, write 1 MiB at 0).   python tools/winwrite_probe.py"""
import ctypes
import mmap
import os
import struct
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dw_win  # noqa: E402

MiB = 2**20
vhd = os.path.join(os.path.realpath(tempfile.gettempdir()), f"dwprobe-{os.getpid()}.vhd")


def dp(lines):
    code, out = dw_win.run_diskpart(lines)
    return code, out


def ps(script):
    code, out, err = dw_win.run_powershell(script, timeout=120)
    return (out or err).strip()


def number():
    code, out, err = dw_win.run_powershell("Get-Disk | Where-Object { $_.Location -like '*" + os.path.basename(vhd) + "' } | ForEach-Object { $_.Number }", timeout=120)
    if not out.strip():
        print("   Get-Disk:", (err or "").strip()[:300], "| all:", ps("Get-Disk | ForEach-Object { \"$($_.Number)=$($_.Location)\" }")[:400])
    return int(out.strip().splitlines()[-1])


def raw_write(n, data, offset=0, lock=True):
    dev = dw_win.RawDevice(rf"\\.\PhysicalDrive{n}", write=True)
    try:
        locked = dev.lock_volumes(n) if lock else []
        buf = mmap.mmap(-1, len(data))
        buf[:] = data
        dev.write_aligned(offset, memoryview(buf))
        dev.flush()
        dev.rescan()
        return f"ok ({len(locked)} volume(s) locked)"
    finally:
        dev.close()


def attempt(n, label, fn=None):
    time.sleep(2.5)
    vols = dw_win.volumes_on_disk(n)
    try:
        r = (fn or (lambda: raw_write(n, os.urandom(MiB))))()
    except Exception as e:
        r = f"FAILED: {e}"
    print(f"{label}: volumes seen {len(vols)} -> {r}")


def mbr(parts):
    """parts: [(type, start_lba, sectors)]"""
    b = bytearray(512)
    for i, (t, s, c) in enumerate(parts):
        b[446 + 16 * i:446 + 16 * (i + 1)] = struct.pack("<B3sB3sII", 0x80 if i == 0 else 0, b"\xfe\xff\xff", t, b"\xfe\xff\xff", s, c)
    b[510:512] = b"\x55\xaa"
    return bytes(b)


def reset(n, lines):
    dp([f"select disk {n}", "clean"])
    time.sleep(1)
    if lines:
        code, out = dp([f"select disk {n}"] + lines)
        if code != 0:
            print("   diskpart:", out.strip().splitlines()[-1][:120])
    time.sleep(2)


code, out = dp([f'create vdisk file="{vhd}" maximum=300 type=expandable', f'select vdisk file="{vhd}"', "attach vdisk"])
print("create:", code)
time.sleep(2)
n = number()
print("disk number", n)
try:
    attempt(n, "A  blank, not initialised")
    reset(n, ["convert mbr", "create partition primary", "format fs=ntfs quick", "assign"])
    attempt(n, "B  MBR + NTFS with a letter")
    reset(n, ["convert gpt", "create partition primary", "format fs=fat32 quick", "assign"])
    attempt(n, "C  GPT + FAT32 with a letter")
    # D: garbage in the first megabytes (a drive after 'erase with random data'), then written again
    reset(n, [])
    raw_write(n, os.urandom(4 * MiB))
    ps(f"Update-Disk -Number {n}")
    attempt(n, "D  random data at the start")
    # E: what a hybrid ISO leaves: an MBR partition that starts at sector 0 and covers the image
    for t in (0x17, 0x00, 0x0c, 0x83, 0xcd):
        reset(n, [])
        img = bytearray(4 * MiB)
        img[:512] = mbr([(t, 0, 400000), (0xef, 400000, 8000)])
        img[32768:32768 + 6] = b"\x01CD001"                      # an ISO9660 volume descriptor at sector 16
        raw_write(n, bytes(img))
        ps(f"Update-Disk -Number {n}")
        attempt(n, f"E  hybrid-ISO layout, partition type 0x{t:02x} from sector 0")
    # F: GPT with a Linux partition and an EFI partition (a Linux installer written as an image)
    reset(n, ["convert gpt", "create partition primary size=100 id=0fc63daf-8483-4772-8e79-3d69d8477de4", "create partition efi size=50", "format fs=fat32 quick"])
    attempt(n, "F  GPT: Linux partition + EFI partition")
    # G: no partition table, a file system from sector 0 ('superfloppy')
    reset(n, ["convert mbr", "create partition primary size=100", "format fs=fat32 quick", "assign"])
    time.sleep(2)
    d = dw_win.RawDevice(rf"\\.\PhysicalDrive{n}", write=False)
    part_start = struct.unpack_from("<I", d.read(0, 512), 446 + 8)[0] * 512
    boot = d.read(part_start, MiB)
    d.close()
    bs = bytearray(boot)
    struct.pack_into("<I", bs, 28, 0)                                # hidden sectors: 0
    raw_write(n, bytes(bs))
    ps(f"Update-Disk -Number {n}")
    attempt(n, "G  file system from sector 0, no partition table")
    attempt(n, "G2 the same, written without locking its volume", lambda: raw_write(n, os.urandom(MiB), lock=False))
    # H: the volume is locked by someone else / a file on it is open
    reset(n, ["convert mbr", "create partition primary", "format fs=ntfs quick", "assign letter=Q"])
    time.sleep(2)
    try:
        f = open("Q:\\busy.txt", "w")
        attempt(n, "H  a file on the drive is open in another program")
        f.close()
    except OSError as e:
        print("H  skipped:", e)
    # I: read-only disk
    reset(n, ["convert mbr", "create partition primary", "format fs=ntfs quick", "attributes disk set readonly"])
    attempt(n, "I  disk marked read-only")
    dp([f"select disk {n}", "attributes disk clear readonly"])
    # J: offline disk
    dp([f"select disk {n}", "offline disk"])
    attempt(n, "J  disk offline")
    dp([f"select disk {n}", "online disk"])
finally:
    dp([f'select vdisk file="{vhd}"', "detach vdisk"])
    try:
        os.remove(vhd)
    except OSError:
        pass
