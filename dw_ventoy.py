"""Multiboot USB with Ventoy (ARCHITECTURE.md §9, decision D-042): install Ventoy on a drive,
update the Ventoy on a drive while its ISOs stay, and tell which Ventoy a drive carries.

DiskWorks does not reimplement Ventoy's boot loader; it writes Ventoy's own official boot
files, fetched on demand from Ventoy's GitHub releases (github.com/ventoy/Ventoy, GPL-3.0)
and checked against the release's sha256.txt:
    boot/boot.img            the MBR boot code (512 bytes)
    boot/core.img.xz         GRUB's core image, written right after the MBR
    ventoy/ventoy.disk.img.xz   the 32 MiB "VTOYEFI" FAT partition (UEFI loaders, GRUB, themes)
    ventoy/version
The layout and every byte written follow Ventoy's own Linux installer (tool/VentoyWorker.sh
and tool/ventoy_lib.sh of the release) and its vtoycli helper:
    sector 0        boot.img[0:446] + partition table; bytes 384-399 a random disk UUID,
                    440-443 a random disk signature; GPT: byte 92 = 0x22 (core.img at LBA 34)
    MBR  LBA 1..2047     core.img (2047 sectors)
    GPT  LBA 1..33       GPT header + entries; LBA 34..2047 core.img (2014 sectors), its byte
                         500 = 0x23; backup entries + header in the last 33 sectors
    partition 1     LBA 2048 .. (4 KiB aligned), exFAT labelled "Ventoy": the ISOs live here
                    (MBR: type 0x07, active; GPT: "Ventoy", basic data)
    partition 2     65536 sectors (32 MiB) right after it: ventoy.disk.img
                    (MBR: type 0xEF; GPT: "VTOYEFI", basic data, attribute bit 63)
Update = Ventoy's "-u": new boot.img[0:440] keeping the disk UUID, new core.img keeping
LBA 2040-2047, new ventoy.disk.img, the GPT attribute fixed; partition 1 is not touched.
Secure Boot support stays on (Ventoy's default; it also boots machines without Secure Boot).
512-byte-sector drives only, as with Ventoy's own installer.
"""
from __future__ import annotations

import hashlib
import io
import json
import lzma
import mmap
import os
import re
import shutil
import struct
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
REPO = "ventoy/Ventoy"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
DL = f"https://github.com/{REPO}/releases/download"
SECTOR = 512
VENTOY_SECTORS = 65536                  # partition 2: 32 MiB
EFI_ATTR = 1 << 63                      # vtoycli gpt -f
BASIC_DATA = uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7")
NEEDED = {"boot/boot.img": "boot.img", "boot/core.img.xz": "core.img.xz",
          "ventoy/ventoy.disk.img.xz": "ventoy.disk.img.xz", "ventoy/version": "version"}
MIN_DISK = 256 * 2**20


# ----------------------------------------------------------------------------
# Layout and partition tables
# ----------------------------------------------------------------------------
def layout(total_sectors: int, style: str) -> dict:
    """Ventoy's format_ventoy_disk_mbr / _gpt arithmetic (no reserved space)."""
    p1_start = 2048
    p1_end = total_sectors - VENTOY_SECTORS - (34 if style == "gpt" else 1)
    p2_start = p1_end + 1
    mod = p2_start % 8                      # 4 KiB alignment of partition 2
    if mod:
        p1_end -= mod
        p2_start = p1_end + 1
    p2_end = p2_start + VENTOY_SECTORS - 1
    if p1_end - p1_start < 2048:
        raise RuntimeError("The drive is too small for Ventoy.")
    return {"style": style, "total": total_sectors, "p1_start": p1_start, "p1_end": p1_end,
            "p2_start": p2_start, "p2_end": p2_end}


def _chs(lba: int, total_sectors: int) -> bytes:
    """CHS triple as fdisk writes it (255 heads / 63 sectors; 1023/254/63 beyond its reach)."""
    heads, spt = 255, 63
    c, rem = divmod(lba, heads * spt)
    h, s = divmod(rem, spt)
    if c > 1023:
        return bytes([254, 0xFF, 0xFF])
    return bytes([h, (s + 1) | ((c >> 8) << 6), c & 0xFF])


def mbr_entry(active: bool, ptype: int, start: int, count: int, total: int) -> bytes:
    return (bytes([0x80 if active else 0]) + _chs(start, total) + bytes([ptype]) + _chs(start + count - 1, total)
            + struct.pack("<II", start, count))


def build_sector0(boot_img: bytes, lay: dict, disk_uuid: bytes, signature: bytes) -> bytes:
    s = bytearray(SECTOR)
    s[0:446] = boot_img[0:446]
    total = lay["total"]
    if lay["style"] == "gpt":
        s[92] = 0x22
        s[446:462] = bytes([0, 0x00, 0x02, 0x00, 0xEE, 0xFF, 0xFF, 0xFF]) + struct.pack("<II", 1, min(total - 1, 0xFFFFFFFF))
    else:
        s[446:462] = mbr_entry(True, 0x07, lay["p1_start"], lay["p1_end"] - lay["p1_start"] + 1, total)
        s[462:478] = mbr_entry(False, 0xEF, lay["p2_start"], VENTOY_SECTORS, total)
    s[384:400] = disk_uuid
    s[440:444] = signature
    s[510:512] = b"\x55\xaa"
    return bytes(s)


def _gpt_entry(type_guid: uuid.UUID, part_guid: uuid.UUID, first: int, last: int, attr: int, name: str) -> bytes:
    nm = name.encode("utf-16-le")[:72].ljust(72, b"\0")
    return type_guid.bytes_le + part_guid.bytes_le + struct.pack("<QQQ", first, last, attr) + nm


def _gpt_header(my_lba: int, alt_lba: int, first_usable: int, last_usable: int, disk_guid: uuid.UUID,
                entries_lba: int, entries_crc: int) -> bytes:
    h = bytearray(struct.pack("<8sIIIIQQQQ16sQIII", b"EFI PART", 0x00010000, 92, 0, 0, my_lba, alt_lba,
                              first_usable, last_usable, disk_guid.bytes_le, entries_lba, 128, 128, entries_crc))
    struct.pack_into("<I", h, 16, zlib.crc32(bytes(h[:92])) & 0xFFFFFFFF)
    return bytes(h).ljust(SECTOR, b"\0")


def build_gpt(lay: dict, disk_guid: uuid.UUID | None = None) -> tuple[bytes, bytes, bytes, bytes]:
    """(primary header, primary entries (32 sectors), backup entries, backup header)."""
    total = lay["total"]
    disk_guid = disk_guid or uuid.uuid4()
    entries = bytearray(128 * 128)
    entries[0:128] = _gpt_entry(BASIC_DATA, uuid.uuid4(), lay["p1_start"], lay["p1_end"], 0, "Ventoy")
    entries[128:256] = _gpt_entry(BASIC_DATA, uuid.uuid4(), lay["p2_start"], lay["p2_end"], EFI_ATTR, "VTOYEFI")
    ecrc = zlib.crc32(bytes(entries)) & 0xFFFFFFFF
    first_usable, last_usable = 34, total - 34
    prim = _gpt_header(1, total - 1, first_usable, last_usable, disk_guid, 2, ecrc)
    back = _gpt_header(total - 1, 1, first_usable, last_usable, disk_guid, total - 33, ecrc)
    return prim, bytes(entries), bytes(entries), back


def fix_gpt_attr(header: bytes, entries: bytes) -> tuple[bytes, bytes, bool]:
    """vtoycli gpt -f: entry 2 named VTOY... gets attribute bit 63; CRCs recomputed."""
    e = bytearray(entries)
    name = e[128 + 56:128 + 128].decode("utf-16-le", "ignore")
    attr = struct.unpack_from("<Q", e, 128 + 48)[0]
    if not name.startswith("VTOY") or attr == EFI_ATTR:
        return header, entries, False
    struct.pack_into("<Q", e, 128 + 48, EFI_ATTR)
    h = bytearray(header)
    struct.pack_into("<I", h, 88, zlib.crc32(bytes(e)) & 0xFFFFFFFF)
    size = struct.unpack_from("<I", h, 12)[0]
    struct.pack_into("<I", h, 16, 0)
    struct.pack_into("<I", h, 16, zlib.crc32(bytes(h[:size])) & 0xFFFFFFFF)
    return bytes(h), bytes(e), True


def read_partitions(read) -> dict:
    """The first two partitions of a disk, MBR or GPT: {"style", "parts": [(start, count, type)]}."""
    s0 = read(0, SECTOR)
    if s0[510:512] != b"\x55\xaa":
        return {"style": "none", "parts": []}
    if s0[450] == 0xEE:
        h = read(SECTOR, SECTOR)
        if h[:8] != b"EFI PART":
            return {"style": "none", "parts": []}
        lba, num, size = struct.unpack_from("<QII", h, 72)
        raw = read(lba * SECTOR, max(1, min(num, 4)) * size)
        parts = []
        for i in range(min(num, 4)):
            ent = raw[i * size:(i + 1) * size]
            first, last, attr = struct.unpack_from("<QQQ", ent, 32)
            if first == 0 and last == 0:
                continue
            parts.append({"start": first, "count": last - first + 1, "type": str(uuid.UUID(bytes_le=ent[:16])),
                          "attr": attr, "name": ent[56:128].decode("utf-16-le", "ignore").rstrip("\0")})
        return {"style": "gpt", "parts": parts}
    parts = []
    for i in range(4):
        e = s0[446 + 16 * i:462 + 16 * i]
        start, count = struct.unpack_from("<II", e, 8)
        if count:
            parts.append({"start": start, "count": count, "type": e[4], "active": e[0] == 0x80})
    return {"style": "mbr", "parts": parts}


# ----------------------------------------------------------------------------
# Read-only FAT12/16 reader (the VTOYEFI partition): enough for Ventoy's version and the
# Secure Boot files, as vtoycli fat does.
# ----------------------------------------------------------------------------
class Fat16:
    def __init__(self, read):
        """read(offset, length) relative to the start of the FAT partition."""
        self.read = read
        bs = read(0, SECTOR)
        (self.bps, self.spc, self.reserved, self.nfats, self.root_entries, total16, _media, self.fatsz,
         ) = struct.unpack_from("<HBHBHHBH", bs, 11)
        if self.bps not in (512, 1024, 2048, 4096) or not self.spc or not self.fatsz:
            raise ValueError("not a FAT12/16 file system")
        total = total16 or struct.unpack_from("<I", bs, 32)[0]
        self.root_off = (self.reserved + self.nfats * self.fatsz) * self.bps
        self.data_off = self.root_off + ((self.root_entries * 32 + self.bps - 1) // self.bps) * self.bps
        self.clusters = (total - self.data_off // self.bps) // self.spc
        self.fat12 = self.clusters < 4085
        self.fat = read(self.reserved * self.bps, self.fatsz * self.bps)

    def _next(self, c: int) -> int:
        if self.fat12:
            v = struct.unpack_from("<H", self.fat, c + c // 2)[0]
            v = v >> 4 if c & 1 else v & 0xFFF
            return v if v < 0xFF8 else -1
        v = struct.unpack_from("<H", self.fat, c * 2)[0]
        return v if v < 0xFFF8 else -1

    def _chain(self, c: int, size: int | None = None) -> bytes:
        out = bytearray()
        csize = self.spc * self.bps
        seen = 0
        while c >= 2 and seen < 65536:
            out += self.read(self.data_off + (c - 2) * csize, csize)
            if size is not None and len(out) >= size:
                break
            c = self._next(c)
            seen += 1
        return bytes(out[:size] if size is not None else out)

    @staticmethod
    def _entries(raw: bytes) -> list[dict]:
        out, lfn = [], {}
        for i in range(0, len(raw) - 31, 32):
            e = raw[i:i + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5:
                lfn = {}
                continue
            if e[11] == 0x0F:
                seq = e[0] & 0x1F
                part = (e[1:11] + e[14:26] + e[28:32]).decode("utf-16-le", "ignore")
                lfn[seq] = part.split("\0")[0].replace("￿", "")
                continue
            short = e[0:8].decode("ascii", "replace").rstrip()
            ext = e[8:11].decode("ascii", "replace").rstrip()
            name = "".join(lfn[k] for k in sorted(lfn)) if lfn else (short + ("." + ext if ext else ""))
            lfn = {}
            if e[11] & 0x08:
                continue    # volume label
            out.append({"name": name, "dir": bool(e[11] & 0x10), "cluster": struct.unpack_from("<H", e, 26)[0],
                        "size": struct.unpack_from("<I", e, 28)[0]})
        return out

    def _dir(self, path: str) -> list[dict]:
        ents = self._entries(self.read(self.root_off, self.root_entries * 32))
        for part in [p for p in path.split("/") if p]:
            hit = next((e for e in ents if e["dir"] and e["name"].lower() == part.lower()), None)
            if hit is None:
                raise FileNotFoundError(path)
            ents = self._entries(self._chain(hit["cluster"]))
        return ents

    def stat(self, path: str) -> dict | None:
        head, _, name = path.strip("/").rpartition("/")
        try:
            return next((e for e in self._dir(head) if e["name"].lower() == name.lower()), None)
        except FileNotFoundError:
            return None

    def read_file(self, path: str) -> bytes:
        e = self.stat(path)
        if e is None or e["dir"]:
            raise FileNotFoundError(path)
        return self._chain(e["cluster"], e["size"]) if e["size"] else b""


def efi_info(read_part) -> dict:
    """Version and Secure Boot from a VTOYEFI partition (read_part(offset, length))."""
    try:
        fat = Fat16(read_part)
        cfg = fat.read_file("/grub/grub.cfg").decode("utf-8", "replace")
        m = re.search(r'VENTOY_VERSION="?([^"\r\n]+)', cfg)
        return {"version": m.group(1) if m else None, "secureBoot": fat.stat("/EFI/BOOT/grubx64_real.efi") is not None}
    except (ValueError, FileNotFoundError, struct.error):
        return {"version": None, "secureBoot": None}


def probe_reader(read, total_sectors: int) -> dict:
    """What Ventoy (if any) a disk carries, from raw reads: is_disk_contains_ventoy + vtoycli fat."""
    pt = read_partitions(read)
    out = {"ventoy": False, "style": pt["style"], "version": None, "secureBoot": None, "dataStart": None, "dataSectors": None,
           "efiStart": None, "dataFs": None}
    parts = pt["parts"]
    if len(parts) < 2 or parts[0]["start"] != 2048 or parts[1]["count"] != VENTOY_SECTORS:
        return out
    p1, p2 = parts[0], parts[1]
    out.update({"ventoy": True, "dataStart": p1["start"], "dataSectors": p1["count"], "efiStart": p2["start"]})
    out.update(efi_info(lambda off, n: read(p2["start"] * SECTOR + off, n)))
    oem = read(p1["start"] * SECTOR, SECTOR)[3:11]
    out["dataFs"] = {b"EXFAT   ": "exfat", b"NTFS    ": "ntfs"}.get(bytes(oem)) or ("fat32" if b"FAT32" in read(p1["start"] * SECTOR, SECTOR)[82:90] else None)
    return out


# ----------------------------------------------------------------------------
# Ventoy release files (window process; fetched on demand, cached in the state folder)
# ----------------------------------------------------------------------------
def cache_root(state_dir: str) -> str:
    return os.path.join(state_dir, "ventoy")


def cached_versions(state_dir: str) -> list[str]:
    root = cache_root(state_dir)
    if not os.path.isdir(root):
        return []
    out = [v for v in os.listdir(root) if re.fullmatch(r"\d+(\.\d+)+", v)
           and all(os.path.isfile(os.path.join(root, v, f)) for f in NEEDED.values())]
    return sorted(out, key=lambda v: tuple(int(x) for x in v.split(".")))


def release_files(state_dir: str, version: str) -> dict:
    """Paths of a cached release's files, checked again (the helper calls this with its own state dir)."""
    if not re.fullmatch(r"\d+(\.\d+)+", str(version or "")):
        raise RuntimeError("Unknown Ventoy version.")
    d = os.path.join(cache_root(state_dir), version)
    paths = {k: os.path.join(d, v) for k, v in NEEDED.items()}
    if not all(os.path.isfile(p) for p in paths.values()):
        raise RuntimeError(f"Ventoy {version} has not been downloaded yet.")
    with open(os.path.join(d, "MANIFEST.json"), encoding="utf-8") as f:
        man = json.load(f)
    for k, p in paths.items():
        if hashlib.sha256(open(p, "rb").read()).hexdigest() != man["files"][k]:
            raise RuntimeError(f"The downloaded Ventoy file {k} has changed since it was checked; download Ventoy again.")
    return paths


def _get(url: str, timeout: float = 60.0, accept: str = "application/octet-stream"):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "DiskWorks-ventoy"})
    return urllib.request.urlopen(req, timeout=timeout)


class Release:
    """Latest-release lookup and download + verify + unpack, with progress for the UI."""

    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.latest: dict | None = None
        self.state: dict = {"phase": "idle", "done": 0, "size": None, "error": None, "version": None}

    def api(self) -> str:
        return os.environ.get("DISKWORKS_VENTOY_API") or API_LATEST

    def dl(self) -> str:
        return os.environ.get("DISKWORKS_VENTOY_DL") or DL

    def check(self) -> dict:
        try:
            try:
                with _get(self.api(), timeout=30, accept="application/vnd.github+json") as r:
                    j = json.loads(r.read().decode("utf-8"))
            except (urllib.error.URLError, OSError, ValueError):
                if os.environ.get("DISKWORKS_VENTOY_API"):
                    raise
                # the API can be rate-limited or blocked; the release page's redirect names the tag too
                with _get(f"https://github.com/{REPO}/releases/latest", timeout=30, accept="text/html") as r:
                    m = re.search(r"/releases/tag/([^/?#]+)$", r.geturl())
                j = {"tag_name": m.group(1) if m else "", "html_url": r.geturl()}
            ver = str(j.get("tag_name") or "").lstrip("v")
            if not re.fullmatch(r"\d+(\.\d+)+", ver):
                raise RuntimeError(f"Unexpected Ventoy release name {j.get('tag_name')!r}")
            self.latest = {"version": ver, "published": j.get("published_at"), "page": j.get("html_url"), "checked": time.time()}
            self.app.info(f"Ventoy: latest release is {ver}")
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.latest = {"error": f"Could not reach GitHub to check for Ventoy: {getattr(e, 'reason', None) or e}", "checked": time.time()}
        return self.latest

    def fetch(self, version: str) -> None:
        """Download ventoy-<v>-linux.tar.gz (it carries the boot files every platform needs),
        check it against the release's sha256.txt, keep only the four files DiskWorks writes."""
        if not re.fullmatch(r"\d+(\.\d+)+", str(version or "")):
            raise RuntimeError("Unknown Ventoy version.")
        with self.lock:
            if self.state["phase"] == "downloading":
                raise RuntimeError("A Ventoy download is already running.")
            self.state = {"phase": "downloading", "done": 0, "size": None, "error": None, "version": version}
        threading.Thread(target=self._fetch, args=(version,), daemon=True, name="ventoy-fetch").start()

    def _fetch(self, version: str) -> None:
        root = cache_root(self.app.sd)
        os.makedirs(root, exist_ok=True)
        name = f"ventoy-{version}-linux.tar.gz"
        tmp = os.path.join(root, f".{name}.part")
        try:
            with _get(f"{self.dl()}/v{version}/sha256.txt", timeout=30) as r:
                sums = r.read().decode("ascii", "replace")
            m = re.search(r"^([0-9a-fA-F]{64})\s+\*?" + re.escape(name) + r"\s*$", sums, flags=re.M)
            if not m:
                raise RuntimeError(f"The release's sha256.txt has no checksum for {name}.")
            want = m.group(1).lower()
            h = hashlib.sha256()
            with _get(f"{self.dl()}/v{version}/{name}") as r, open(tmp, "wb") as f:
                self.state["size"] = int(r.headers.get("Content-Length") or 0) or None
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    self.state["done"] += len(chunk)
            if h.hexdigest() != want:
                raise RuntimeError(f"The Ventoy download does not match its published SHA-256 (expected {want[:16]}…, got {h.hexdigest()[:16]}…).")
            self.state["phase"] = "unpacking"
            files = {}
            with tarfile.open(tmp, "r:gz") as tar:
                for m_ in tar.getmembers():
                    parts = [x for x in m_.name.split("/") if x not in ("", ".")]
                    rel = "/".join(parts[1:])                # drop the ventoy-<v>/ folder
                    if rel in NEEDED and m_.isfile() and m_.size < 64 * 2**20:
                        files[rel] = tar.extractfile(m_).read()
            missing = [k for k in NEEDED if k not in files]
            if missing:
                raise RuntimeError("The Ventoy release does not contain " + ", ".join(missing))
            check_release_files(files, version)
            dest = os.path.join(root, version)
            stage = dest + ".new"
            shutil.rmtree(stage, ignore_errors=True)
            os.makedirs(stage)
            for k, data in files.items():
                with open(os.path.join(stage, NEEDED[k]), "wb") as f:
                    f.write(data)
            with open(os.path.join(stage, "MANIFEST.json"), "w", encoding="utf-8") as f:
                json.dump({"version": version, "source": f"{self.dl()}/v{version}/{name}", "sha256": want,
                           "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}, "fetched": time.time()}, f, indent=1)
            shutil.rmtree(dest, ignore_errors=True)
            os.replace(stage, dest)
            self.state["phase"] = "ready"
            self.app.info(f"Ventoy {version} downloaded and verified (SHA-256 {want[:16]}…)")
        except Exception as e:
            self.state.update({"phase": "error", "error": str(e)})
            self.app.info(f"Ventoy download failed: {e}")
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass


def check_release_files(files: dict, version: str) -> None:
    """Sanity checks on Ventoy's files before they are cached (sizes, version, FAT image)."""
    if len(files["boot/boot.img"]) != 512 or files["boot/boot.img"][510:512] != b"\x55\xaa":
        raise RuntimeError("Ventoy's boot.img is not a 512-byte boot sector.")
    if files["ventoy/version"].decode("ascii", "replace").strip() != version:
        raise RuntimeError("Ventoy's version file does not match the release.")
    core = lzma.decompress(files["boot/core.img.xz"])
    # core.img comes padded to 2047 sectors (LBA 1-2047, MBR); on GPT only the first 2014 fit
    # (LBA 34-2047), as in Ventoy's own installer, so everything after them must be padding
    if not 4096 <= len(core) <= 2047 * 512 or any(core[2014 * 512:]):
        raise RuntimeError(f"Ventoy's core.img ({len(core):,} bytes) does not fit in the space before partition 1.")
    img = lzma.decompress(files["ventoy/ventoy.disk.img.xz"])
    if len(img) != VENTOY_SECTORS * SECTOR:
        raise RuntimeError(f"Ventoy's ventoy.disk.img is {len(img):,} bytes, not 32 MiB.")
    info = efi_info(lambda off, n: img[off:off + n])
    if info["version"] != version:
        raise RuntimeError(f"Ventoy's EFI image says version {info['version']}, not {version}.")


# ----------------------------------------------------------------------------
# Helper side: probe, install, update (root / administrator)
# ----------------------------------------------------------------------------
class _Writer:
    """Sector-aligned writes through a RawDevice (Windows needs aligned buffers)."""

    def __init__(self, dev):
        self.dev = dev

    def write(self, offset: int, data: bytes) -> None:
        assert offset % SECTOR == 0
        n = len(data)
        padded = ((n + SECTOR - 1) // SECTOR) * SECTOR
        pos = 0
        chunk = 4 << 20
        while pos < padded:
            size = min(chunk, padded - pos)
            buf = mmap.mmap(-1, size)
            piece = data[pos:pos + size]
            buf[:len(piece)] = piece
            self.dev.write_aligned(offset + pos, memoryview(buf)[:size])
            buf.close()
            pos += size

    def read(self, offset: int, length: int) -> bytes:
        return bytes(self.dev.read(offset, length))


def _disk_sectors(disk: dict) -> int:
    if int(disk.get("logicalSector") or 512) != 512:
        raise RuntimeError("Ventoy works only on drives with 512-byte sectors; this drive uses "
                           f"{disk.get('logicalSector')}-byte sectors.")
    return int(disk["size"]) // SECTOR


def ventoy_probe(helper, rid: int, args: dict) -> dict:
    disk = helper.find_disk(str(args.get("disk")))
    dev = helper.open_ro(disk)
    try:
        total = int(disk["size"]) // SECTOR
        return probe_reader(lambda off, n: bytes(dev.read(off, n)), total)
    finally:
        dev.close()


def _load(state_dir: str, version: str) -> dict:
    paths = release_files(state_dir, version)
    boot = open(paths["boot/boot.img"], "rb").read()
    core = lzma.decompress(open(paths["boot/core.img.xz"], "rb").read())
    efi = lzma.decompress(open(paths["ventoy/ventoy.disk.img.xz"], "rb").read())
    return {"boot": boot, "core": core, "efi": efi}


def _core_for(style: str, core: bytes) -> tuple[int, bytes]:
    """(first LBA, data) of core.img as Ventoy writes it for this partition style."""
    if style == "gpt":
        c = bytearray(core[:2014 * SECTOR].ljust(2014 * SECTOR, b"\0"))
        c[17908 - 34 * SECTOR] = 0x23
        return 34, bytes(c)
    return 1, core[:2047 * SECTOR].ljust(2047 * SECTOR, b"\0")


def ventoy_install(helper, rid: int, args: dict) -> dict:
    """Ventoy2Disk -i: erase the drive, write Ventoy, format partition 1 exFAT."""
    import dw_image
    disk = helper.find_disk(str(args.get("disk")))
    dw_image._guard_target(disk, bool(args.get("override")))
    style = "gpt" if args.get("style") == "gpt" else "mbr"
    version = str(args.get("version") or "")
    label = re.sub(r"[^A-Za-z0-9 _-]", "", str(args.get("label") or "Ventoy"))[:11] or "Ventoy"
    total = _disk_sectors(disk)
    if total * SECTOR < MIN_DISK:
        raise RuntimeError("The drive is too small for Ventoy (at least 256 MiB).")
    files = _load(helper.state_dir, version)
    lay = layout(total, style)
    log = helper.log_cmd(rid)
    helper.note(rid, f"Installing Ventoy {version} on {disk['name']} ({style.upper()})")
    t0 = time.time()
    dev = dw_image._open_disk_for_write(helper, disk, log)
    w = _Writer(dev)
    try:
        zero = bytes(1 << 20)
        helper.progress(rid, phase="write", bytes=0, total=4, speed=0, eta=None, elapsed=0)
        w.write(0, zero)                                             # old boot code and tables
        w.write((total * SECTOR - len(zero)) // SECTOR * SECTOR, zero)   # an old GPT backup at the end
        disk_uuid, signature = uuid.uuid4().bytes, uuid.uuid4().bytes[12:16]
        w.write(0, build_sector0(files["boot"], lay, disk_uuid, signature))
        if style == "gpt":
            prim, ents, bents, back = build_gpt(lay)
            w.write(1 * SECTOR, prim)
            w.write(2 * SECTOR, ents)
            w.write((total - 33) * SECTOR, bents)
            w.write((total - 1) * SECTOR, back)
        lba, core = _core_for(style, files["core"])
        w.write(lba * SECTOR, core)
        helper.progress(rid, phase="write", bytes=2, total=4, speed=0, eta=None, elapsed=time.time() - t0)
        w.write(lay["p2_start"] * SECTOR, files["efi"])
        dev.flush()
        log(f"ventoy install {disk['path']} {style}", 0, (time.time() - t0) * 1000,
            f"partition 1 LBA {lay['p1_start']}-{lay['p1_end']}, partition 2 LBA {lay['p2_start']}-{lay['p2_end']}", "Write Ventoy")
    finally:
        dev.close()
    dw_image._post_write(disk, log)
    helper.progress(rid, phase="format", bytes=3, total=4, speed=0, eta=None, elapsed=time.time() - t0)
    cluster = 128 * 1024 if total * SECTOR > 32 * 10**9 else 32 * 1024
    _format_data(helper, rid, disk, label, cluster, log)
    helper.progress(rid, phase="format", bytes=4, total=4, speed=0, eta=None, elapsed=time.time() - t0)
    return {"version": version, "style": style, "label": label, "elapsed": time.time() - t0,
            "dataSectors": lay["p1_end"] - lay["p1_start"] + 1}


def _format_data(helper, rid: int, disk: dict, label: str, cluster: int, log) -> None:
    """Partition 1 -> exFAT with the platform's own formatter (Ventoy uses its mkexfatfs)."""
    if IS_WIN:
        import dw_win
        n = int(disk["number"])
        script = (f"$p = $null; for ($i = 0; $i -lt 40 -and -not $p; $i++) {{ Update-Disk -Number {n} -ErrorAction SilentlyContinue; "
                  f"$p = Get-Partition -DiskNumber {n} -PartitionNumber 1 -ErrorAction SilentlyContinue; if (-not $p) {{ Start-Sleep -Milliseconds 500 }} }}\n"
                  "if (-not $p) { throw 'Windows did not pick up the new partition table.' }\n"
                  f"Format-Volume -Partition $p -FileSystem exFAT -NewFileSystemLabel '{label}' -AllocationUnitSize {cluster} -Force -Confirm:$false | Out-Null\n"
                  f"$p = Get-Partition -DiskNumber {n} -PartitionNumber 1\n"
                  "if (-not $p.DriveLetter -or $p.DriveLetter -eq [char]0) { $p | Add-PartitionAccessPath -AssignDriveLetter -ErrorAction SilentlyContinue }\n")
        code, out, err = dw_win.run_powershell(script, timeout=600, log=log, title="Format Ventoy partition (exFAT)")
        if code != 0:
            raise RuntimeError("Formatting the Ventoy partition failed: " + (err or out).strip()[-300:])
        return
    if IS_MAC:
        import dw_mac
        dw_mac.unmount_disk(disk["name"], log=log)
        part = disk["path"].replace("/dev/disk", "/dev/rdisk") + "s1"
        code, out = dw_mac.run(["/sbin/newfs_exfat", "-v", label, part], timeout=600, log=log,
                               title="Format Ventoy partition (exFAT)")
        if code != 0:
            raise RuntimeError("Formatting the Ventoy partition failed: " + out.strip()[-300:])
        dw_mac.mount_disk(disk["name"], log=log)
        return
    import dw_linux
    import dw_ops
    import dw_ops_exec
    if not (shutil.which("mkfs.exfat") or dw_linux.tool("mkfs.exfat")):
        raise RuntimeError("Ventoy was written, but mkfs.exfat is missing, so its data partition could not be formatted. "
                           "Install exfatprogs (or exfat-utils), then use Install again.")
    dev = dw_ops.part_device(disk, 1)
    dw_ops_exec.wait_for_device(dev, timeout=20)
    code, out = dw_linux.run(["mkfs.exfat", "-L", label, "-c", f"{cluster // 1024}K", dev], timeout=600, log=log,
                             title="Format Ventoy partition (exFAT)")
    if code != 0:
        raise RuntimeError("Formatting the Ventoy partition failed: " + out.strip()[-300:])
    dw_linux.reread_table(disk["path"], log=log)


def ventoy_update(helper, rid: int, args: dict) -> dict:
    """Ventoy2Disk -u: new boot code and EFI partition, partition 1 (the ISOs) untouched."""
    import dw_image
    disk = helper.find_disk(str(args.get("disk")))
    dw_image._guard_target(disk, bool(args.get("override")))
    version = str(args.get("version") or "")
    _disk_sectors(disk)
    files = _load(helper.state_dir, version)
    log = helper.log_cmd(rid)
    t0 = time.time()
    rd = helper.open_ro(disk)
    try:
        before = probe_reader(lambda off, n: bytes(rd.read(off, n)), int(disk["size"]) // SECTOR)
    finally:
        rd.close()
    if not before["ventoy"]:
        raise RuntimeError(f"{disk['name']} does not carry Ventoy; install it instead (that erases the drive).")
    helper.note(rid, f"Updating Ventoy {before.get('version') or '(unknown)'} → {version} on {disk['name']}; the ISOs stay")
    dev = dw_image._open_disk_for_write(helper, disk, log)
    w = _Writer(dev)
    try:
        s0 = bytearray(w.read(0, SECTOR))
        gpt = s0[450] == 0xEE
        keep_uuid = bytes(s0[384:400])
        s0[0:440] = files["boot"][0:440]
        s0[384:400] = keep_uuid
        if gpt:
            s0[92] = 0x22
        elif s0[446] == 0x00 and s0[462] == 0x80:      # partition 1 active, partition 2 not
            s0[446], s0[462] = 0x80, 0x00
        rsv = w.read(2040 * SECTOR, 8 * SECTOR)
        w.write(0, bytes(s0))
        lba, core = _core_for("gpt" if gpt else "mbr", files["core"])
        w.write(lba * SECTOR, core)
        w.write(2040 * SECTOR, rsv)
        w.write(before["efiStart"] * SECTOR, files["efi"])
        fixed = False
        if gpt:
            total = int(disk["size"]) // SECTOR
            ph = w.read(1 * SECTOR, SECTOR)
            pe = w.read(2 * SECTOR, 128 * 128)
            ph2, pe2, fixed = fix_gpt_attr(ph, pe)
            if fixed:
                bh = w.read((total - 1) * SECTOR, SECTOR)
                be = w.read((total - 33) * SECTOR, 128 * 128)
                bh2, be2, _ = fix_gpt_attr(bh, be)
                w.write(1 * SECTOR, ph2)
                w.write(2 * SECTOR, pe2)
                w.write((total - 33) * SECTOR, be2)
                w.write((total - 1) * SECTOR, bh2)
        dev.flush()
        log(f"ventoy update {disk['path']}", 0, (time.time() - t0) * 1000,
            f"{before.get('version')} -> {version}; {'GPT' if gpt else 'MBR'}; EFI partition at LBA {before['efiStart']}"
            + ("; GPT attribute fixed" if fixed else ""), "Update Ventoy")
    finally:
        dev.close()
    dw_image._post_write(disk, log)
    notes = []
    if before.get("secureBoot") is False:
        notes.append("This drive had Secure Boot support switched off; the updated Ventoy has it on (Ventoy's default).")
    return {"version": version, "from": before.get("version"), "style": "gpt" if gpt else "mbr", "elapsed": time.time() - t0, "notes": notes}


def helper_verbs(helper) -> dict:
    return {"ventoy_probe": lambda rid, args: ventoy_probe(helper, rid, args),
            "ventoy_install": lambda rid, args: ventoy_install(helper, rid, args),
            "ventoy_update": lambda rid, args: ventoy_update(helper, rid, args)}


# ----------------------------------------------------------------------------
# The ISOs on a Ventoy drive (window process, as the user, on the mounted data partition).
# Ventoy finds every .iso/.img/.wim/.vhd(x)/.efi/.vtoy anywhere on partition 1, skipping
# folders that hold a .ventoyignore file; ventoy/ventoy.json is its optional configuration.
# ----------------------------------------------------------------------------
BOOT_EXT = (".iso", ".img", ".wim", ".vhd", ".vhdx", ".efi", ".vtoy")
FAT32_MAX = 4 * 2**30 - 1


def list_isos(mount: str, max_depth: int = 6) -> dict:
    root = os.path.realpath(mount)
    files = []
    for cur, dirs, names in os.walk(root):
        depth = os.path.relpath(cur, root).count(os.sep) + (0 if cur == root else 1)
        if ".ventoyignore" in names or depth >= max_depth:
            dirs[:] = []
            if ".ventoyignore" in names:
                continue
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("System Volume Information", "$RECYCLE.BIN")]
        for n in names:
            if n.lower().endswith(BOOT_EXT) and not n.startswith("."):
                p = os.path.join(cur, n)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                files.append({"rel": os.path.relpath(p, root).replace(os.sep, "/"), "size": st.st_size, "mtime": st.st_mtime})
    files.sort(key=lambda f: f["rel"].lower())
    du = shutil.disk_usage(root)
    return {"mount": mount, "files": files, "free": du.free, "total": du.total,
            "config": os.path.isfile(os.path.join(root, "ventoy", "ventoy.json"))}


def _inside(mount: str, rel: str) -> str:
    root = os.path.realpath(mount)
    p = os.path.realpath(os.path.join(root, rel))
    if os.path.commonpath([root, p]) != root or p == root:
        raise RuntimeError("That file is not on the Ventoy drive.")
    return p


class IsoCopy:
    """Copy one file onto the Ventoy partition with progress; SHA-256 while it goes."""

    def __init__(self, app):
        self.app = app
        self.state: dict = {"running": False}
        self.cancel = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self, src: str, mount: str, fs: str | None, subdir: str = "", overwrite: bool = False) -> dict:
        if self.thread and self.thread.is_alive():
            raise RuntimeError("A copy is already running.")
        if not os.path.isfile(src):
            raise RuntimeError(f"{src} is not a file.")
        size = os.path.getsize(src)
        name = os.path.basename(src)
        if not name.lower().endswith(BOOT_EXT):
            raise RuntimeError("Ventoy boots .iso, .img, .wim, .vhd, .vhdx, .efi and .vtoy files.")
        if (fs or "").lower() in ("fat32", "vfat", "fat") and size > FAT32_MAX:
            raise RuntimeError("The Ventoy partition is FAT32, which cannot hold files of 4 GiB or more.")
        dest = _inside(mount, os.path.join(subdir or "", name))
        if os.path.exists(dest) and not overwrite:
            raise RuntimeError(f"{name} is already on the drive.")
        free = shutil.disk_usage(os.path.realpath(mount)).free + (os.path.getsize(dest) if os.path.exists(dest) else 0)
        if size > free:
            raise RuntimeError(f"Not enough room: {name} needs {size / 2**30:.2f} GiB, {free / 2**30:.2f} GiB is free.")
        self.cancel.clear()
        self.state = {"running": True, "name": name, "dest": dest, "done": 0, "size": size, "t0": time.time(), "error": None, "sha256": None}
        self.thread = threading.Thread(target=self._copy, args=(src, dest), daemon=True, name="ventoy-copy")
        self.thread.start()
        return self.state

    def _copy(self, src: str, dest: str) -> None:
        tmp = dest + ".dwpart"
        h = hashlib.sha256()
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(src, "rb") as fi, open(tmp, "wb") as fo:
                while True:
                    if self.cancel.is_set():
                        raise RuntimeError("Cancelled.")
                    chunk = fi.read(8 << 20)
                    if not chunk:
                        break
                    fo.write(chunk)
                    h.update(chunk)
                    self.state["done"] += len(chunk)
                self.state["phase"] = "flush"
                fo.flush()
                os.fsync(fo.fileno())
            os.replace(tmp, dest)
            self.state["sha256"] = h.hexdigest()
            self.app.info(f"Copied {os.path.basename(dest)} to the Ventoy drive (SHA-256 {h.hexdigest()[:16]}…)")
        except Exception as e:
            self.state["error"] = str(e)
            try:
                os.remove(tmp)
            except OSError:
                pass
        finally:
            self.state.update({"running": False, "t1": time.time()})


def remove_iso(mount: str, rel: str) -> None:
    p = _inside(mount, rel)
    if not p.lower().endswith(BOOT_EXT) or not os.path.isfile(p):
        raise RuntimeError("Only boot files (.iso, .img, …) can be removed here.")
    os.remove(p)
    # forget it in DiskWorks' record on the stick and in Ventoy's auto_memdisk list
    try:
        import dw_catalog
        rel_n = os.path.relpath(p, os.path.realpath(mount)).replace(os.sep, "/")
        rec = dw_catalog.read_stick_record(mount)
        gone = [k for k, r in rec.items() if (r.get("rel") or r.get("file")) == rel_n]
        if gone:
            for k in gone:
                rec.pop(k)
            dw_catalog.write_stick_record(mount, rec)
        dw_catalog.ventoy_memdisk(mount, remove=rel_n)
        if rel_n in dw_catalog.read_keep(mount):
            dw_catalog.set_keep(mount, rel_n, False)
    except (OSError, ValueError):
        pass
