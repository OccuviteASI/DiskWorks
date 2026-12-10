"""Drive tests and secure erase (0.9.1), helper side (raw access, administrator / root):

  surface_scan   read the whole drive; unreadable ranges are narrowed down to 64 KiB and listed,
                 the drive is not changed.
  surface_fill   overwrite the whole drive, then (optionally) read it back:
                   pattern "test"   every 1 MiB block carries its own offset (a hash of it), so a
                                    drive that lies about its size (counterfeit sticks wrap around or
                                    drop writes) shows where its real capacity ends;
                   pattern "zeros"  secure erase, one pass of zeros (verify: all zero);
                   pattern "random" secure erase, one pass of random data (verify: per-block hashes).
                 One pass is enough on today's drives (NIST SP 800-88 "Clear"); on SSDs areas the
                 drive has set aside itself are not reachable by any overwrite.
"""
from __future__ import annotations

import hashlib
import mmap
import os
import time

import dw_image

BLOCK = 4 * 2**20
UNIT = 2**20            # the test pattern's granularity
PROBE = 64 * 1024       # bad ranges are narrowed down to this


def _test_block(offset: int) -> bytes:
    return hashlib.sha256(b"DiskWorks surface test" + offset.to_bytes(8, "little")).digest() * (UNIT // 32)


def surface_scan(helper, rid: int, args: dict) -> dict:
    disk = helper.find_disk(str(args.get("disk")))
    size = int(disk["size"])
    dev = dw_image._open_disk_for_read(helper, disk)
    pr = dw_image.Progress(helper, rid, size, "scan")
    bad: list[list[int]] = []
    slow = 0
    pos, t0 = 0, time.time()
    helper.note(rid, f"Reading every sector of {disk['name']} ({disk.get('model')})")
    try:
        while pos < size:
            helper.check_cancel()
            n = min(BLOCK, size - pos)
            t = time.time()
            try:
                data = dev.read(pos, n)
                if len(data) < n:
                    raise OSError("short read")
            except OSError:
                # find the unreadable pieces inside this block
                p = pos
                while p < pos + n:
                    m = min(PROBE, pos + n - p)
                    try:
                        if len(dev.read(p, m)) < m:
                            raise OSError("short read")
                    except OSError:
                        if bad and bad[-1][0] + bad[-1][1] == p:
                            bad[-1][1] += m
                        else:
                            bad.append([p, m])
                    p += m
            if time.time() - t > 2.0:
                slow += 1
            pos += n
            pr.tick(pos)
        pr.tick(pos, force=True)
    finally:
        dev.close()
    el = time.time() - t0
    return {"kind": "scan", "size": size, "bad": bad[:500], "badBytes": sum(b[1] for b in bad), "badRanges": len(bad),
            "slowBlocks": slow, "elapsed": el, "speed": size / el if el > 0 else 0}


def surface_fill(helper, rid: int, args: dict) -> dict:
    disk = helper.find_disk(str(args.get("disk")))
    dw_image._guard_target(disk, False)
    pattern = str(args.get("pattern") or "zeros")
    if pattern not in ("test", "zeros", "random"):
        raise RuntimeError("Unknown pattern.")
    verify = bool(args.get("verify", True))
    size = int(disk["size"])
    sector = int(disk.get("logicalSector") or 512)
    log = helper.log_cmd(rid)
    helper.note(rid, {"test": "Writing a test pattern to", "zeros": "Overwriting with zeros:", "random": "Overwriting with random data:"}[pattern]
                + f" {disk['name']} ({disk.get('model')})")
    dev = dw_image._open_disk_for_write(helper, disk, log, clean=True)
    buf = mmap.mmap(-1, BLOCK)
    mv = memoryview(buf)
    hashes: list[bytes] = []
    t0 = time.time()
    write_err = None
    pos = 0
    try:
        pr = dw_image.Progress(helper, rid, size, "write")
        while pos < size:
            helper.check_cancel()
            n = min(BLOCK, size - pos)
            n -= n % sector
            if n <= 0:
                break
            if pattern == "test":
                for off in range(0, n, UNIT):
                    piece = _test_block(pos + off)[:min(UNIT, n - off)]
                    mv[off:off + len(piece)] = piece
            elif pattern == "random":
                mv[:n] = os.urandom(n)
                hashes.append(hashlib.blake2b(mv[:n], digest_size=16).digest())
            elif pos == 0 or n != BLOCK:
                mv[:n] = bytes(n)
            try:
                dev.write_aligned(pos, mv[:n])
            except OSError as e:
                write_err = {"offset": pos, "message": str(e)}
                break
            pos += n
            pr.tick(pos)
        dev.flush()
        pr.tick(pos, force=True)
        written = pos
        result = {"kind": pattern, "size": size, "written": written, "writeError": write_err, "verified": None,
                  "firstBad": None, "badBlocks": 0}
        if verify and written:
            pr = dw_image.Progress(helper, rid, written, "verify")
            pos, first_bad, bad, i, good = 0, None, 0, 0, 0
            zero = bytes(BLOCK)
            while pos < written:
                helper.check_cancel()
                n = min(BLOCK, written - pos)
                try:
                    data = dev.read(pos, n)
                except OSError:
                    data = b""
                if pattern == "test":
                    ok = len(data) == n
                    for off in range(0, n if ok else 0, UNIT):     # megabyte by megabyte: how much really holds data
                        m = min(UNIT, n - off)
                        if data[off:off + m] == _test_block(pos + off)[:m]:
                            good += m
                        else:
                            ok = False
                            if first_bad is None:
                                first_bad = pos + off
                elif pattern == "random":
                    ok = len(data) == n and hashlib.blake2b(data, digest_size=16).digest() == hashes[i]
                else:
                    ok = data == zero[:n]
                if not ok:
                    bad += 1
                    if first_bad is None:
                        first_bad = pos
                pos += n
                i += 1
                pr.tick(pos)
            pr.tick(pos, force=True)
            result.update({"verified": bad == 0 and not write_err, "firstBad": first_bad, "badBlocks": bad,
                           "goodBytes": good if pattern == "test" else None})
        result["elapsed"] = time.time() - t0
        log(f"{pattern} fill {disk['path']}", 0, result["elapsed"] * 1000, f"{written:,} bytes", "Overwrite drive")
        try:
            dev.rescan()
        except Exception:
            pass
        return result
    finally:
        dev.close()
        dw_image._post_write(disk, log)


def helper_verbs(helper) -> dict:
    return {
        "surface_scan": lambda rid, args: surface_scan(helper, rid, args),
        "surface_fill": lambda rid, args: surface_fill(helper, rid, args),
    }
