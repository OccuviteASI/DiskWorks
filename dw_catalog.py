"""Utility catalogue (ARCHITECTURE.md §9, decision D-043): bootable tools like Rufus offers
(FreeDOS, Memtest86+, GParted Live, SystemRescue, ...), downloaded on request from each
publisher's own site and checked against the checksum the publisher itself publishes. Nothing
is bundled or mirrored. A download whose checksum cannot be found is refused, never used.

The newest version is looked up each time:
  sf    a SourceForge project's RSS feed (folder names carry the version)
  gh    github.com/<repo>/releases/latest (the redirect names the tag; no API rate limit),
        and the release's asset list for file names that embed a build date
  dir   a plain directory listing (ibiblio for FreeDOS)
Zip-wrapped images (FreeDOS, Memtest86+, Super Grub2 Disk) are unpacked after the zip
itself has been verified. The result is a file in Downloads/DiskWorks that the Image tab
writes to a drive or copies onto a Ventoy drive.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

SF = "https://downloads.sourceforge.net/project"
UA = "DiskWorks-catalog"
DIGEST_LEN = {32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}
PREFER = ("sha256", "sha512", "sha1", "md5")

# Each entry: id, name, what it is for, licence, home page, how to find the newest version,
# and how to build the file + checksum URLs from it.  use: "ventoy" (copy onto a Ventoy
# drive), "write" (write to a drive by itself), or both.
CATALOG = [
    {"id": "freedos-usb", "name": "FreeDOS (USB drive)", "licence": "GPL", "home": "https://www.freedos.org/",
     "blurb": "DOS on a USB stick: BIOS and firmware updates, old DOS tools. Writes FreeDOS's own LiteUSB image; copy your tools onto it afterwards.",
     "find": {"kind": "dir", "url": "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/", "re": r'href="(\d+\.\d+)/"'},
     "file": "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/FD{vv}-LiteUSB.zip",
     "sums": ["https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/verify.txt",
              "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/VERIFY.TXT",
              "https://www.freedos.org/download/verify.txt"],
     "member": r"\.img$", "use": ["write"]},
    {"id": "freedos-cd", "name": "FreeDOS (LiveCD, for Ventoy)", "licence": "GPL", "home": "https://www.freedos.org/",
     "blurb": "The FreeDOS live/installer ISO; boots from a Ventoy drive.",
     "find": {"kind": "dir", "url": "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/", "re": r'href="(\d+\.\d+)/"'},
     "file": "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/FD{vv}-LiveCD.zip",
     "sums": ["https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/verify.txt",
              "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/VERIFY.TXT",
              "https://www.freedos.org/download/verify.txt"],
     "member": r"\.iso$", "use": ["ventoy"]},
    {"id": "memtest86plus", "name": "Memtest86+", "licence": "GPL-2.0", "home": "https://www.memtest.org/",
     "blurb": "Memory (RAM) tester; boots on BIOS and UEFI.",
     "find": {"kind": "gh", "repo": "memtest86plus/memtest86plus", "strip": "v"},
     "file": "https://memtest.org/download/v{v}/mt86plus_{v}_64.iso.zip",
     "sums": ["https://memtest.org/download/v{v}/sha256sum.txt", "https://memtest.org/download/v{v}/SHA256SUMS",
              "https://memtest.org/download/v{v}/mt86plus_{v}_64.iso.zip.sha256"],
     "member": r"\.iso$", "use": ["ventoy", "write"]},
    {"id": "gparted", "name": "GParted Live", "licence": "GPL", "home": "https://gparted.org/",
     "blurb": "Partition editor on a small Linux live system.",
     "find": {"kind": "sf", "project": "gparted", "path": "/gparted-live-stable", "re": r"/gparted-live-stable/(\d+\.\d+\.\d+-\d+)/"},
     "file": SF + "/gparted/gparted-live-stable/{v}/gparted-live-{v}-amd64.iso",
     "sums": [SF + "/gparted/gparted-live-stable/{v}/gparted-live-{v}-README.md", SF + "/gparted/gparted-live-stable/{v}/CHECKSUMS.TXT"],
     "use": ["ventoy", "write"]},
    {"id": "systemrescue", "name": "SystemRescue", "licence": "GPL", "home": "https://www.system-rescue.org/",
     "blurb": "Linux rescue toolkit: file system repair, data recovery, partitioning, networking.",
     "find": {"kind": "sf", "project": "systemrescuecd", "path": "/sysresccd-x86", "re": r"/sysresccd-x86/(\d+\.\d+)/"},
     "file": SF + "/systemrescuecd/sysresccd-x86/{v}/systemrescue-{v}-amd64.iso",
     "sums": [SF + "/systemrescuecd/sysresccd-x86/{v}/systemrescue-{v}-amd64.iso.sha256"],
     "use": ["ventoy", "write"]},
    {"id": "rescuezilla", "name": "Rescuezilla", "licence": "GPL-3.0", "home": "https://rescuezilla.com/",
     "blurb": "Point-and-click disk backup, restore and cloning (Clonezilla-compatible).",
     "find": {"kind": "gh", "repo": "rescuezilla/rescuezilla", "asset": r"rescuezilla-[\d.]+-64bit\.(\w+)\.iso", "prefer": ["resolute", "questing", "noble"]},
     "file": "https://github.com/rescuezilla/rescuezilla/releases/download/{tag}/{asset}",
     "sums": ["https://github.com/rescuezilla/rescuezilla/releases/download/{tag}/SHA256SUM"],
     "use": ["ventoy", "write"]},
    {"id": "shredos", "name": "ShredOS (nwipe)", "licence": "GPL-2.0", "home": "https://github.com/PartialVolume/shredos.x86_64",
     "blurb": "Securely erases whole drives (nwipe). Boot it, pick the drives, wipe.",
     "find": {"kind": "gh", "repo": "PartialVolume/shredos.x86_64", "asset": r"shredos-[^\"/]*_x86-64_v[\d.]+_\d{8}\.img"},
     "file": "https://github.com/PartialVolume/shredos.x86_64/releases/download/{tag}/{asset}",
     "sums": ["https://github.com/PartialVolume/shredos.x86_64/releases/download/{tag}/{asset}.sha1"],
     "use": ["ventoy", "write"]},
    {"id": "supergrub2", "name": "Super Grub2 Disk", "licence": "GPL-3.0", "home": "https://www.supergrubdisk.org/",
     "blurb": "Finds and boots installed systems whose boot loader is broken.",
     "find": {"kind": "sf", "project": "supergrub2", "path": "/", "re": r"^/(\d+\.\d+s\d+)/"},
     "file": SF + "/supergrub2/{v}/super_grub2_disk_{v}/supergrub2-{v}-multiarch-USB.img.zip",
     "sums": [SF + "/supergrub2/{v}/super_grub2_disk_{v}/supergrub2-{v}-multiarch-USB.img.zip.sha256"],
     "member": r"\.img$", "use": ["write"]},
    {"id": "netbootxyz", "name": "netboot.xyz", "licence": "Apache-2.0", "home": "https://netboot.xyz/",
     "blurb": "A tiny menu that installs or runs dozens of systems and tools over the network.",
     "find": {"kind": "gh", "repo": "netbootxyz/netboot.xyz"},
     "file": "https://github.com/netbootxyz/netboot.xyz/releases/download/{tag}/netboot.xyz.iso",
     "sums": ["https://github.com/netbootxyz/netboot.xyz/releases/download/{tag}/netboot.xyz-sha256-checksums.txt"],
     "use": ["ventoy", "write"]},
]


def _get(url: str, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    return urllib.request.urlopen(req, timeout=timeout)


def _text(url: str, limit: int = 4 << 20) -> str:
    with _get(url) as r:
        return r.read(limit).decode("utf-8", "replace")


def vkey(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else -1 for x in re.split(r"[.\-s]", v))


def parse_sums(text: str, filename: str) -> tuple[str, str] | None:
    """(algorithm, hex digest) for `filename` from a checksum file in any of the usual forms
    (`<hex>  name`, `<hex> *name`, `SHA256 (name) = <hex>`, Markdown sections, ...)."""
    found = {}
    base = os.path.basename(filename).lower()
    for line in text.splitlines():
        low = line.lower()
        names = re.findall(r"[^\s*()=:`]+", low)
        if base not in [os.path.basename(n) for n in names]:
            continue
        for tok in re.findall(r"\b[0-9a-f]{32,128}\b", low):
            algo = DIGEST_LEN.get(len(tok))
            # a 128-hex line under a BLAKE2 heading is not SHA-512
            if algo and not (algo == "sha512" and "b2" in low):
                found.setdefault(algo, tok)
    for a in PREFER:
        if a in found:
            return a, found[a]
    return None


def parse_sums_sections(text: str, filename: str) -> tuple[str, str] | None:
    """Like parse_sums, but honours section headings ("### SHA256SUMS:") that tell which
    algorithm the lines below them use (GParted's README)."""
    algo_now = None
    found = {}
    base = os.path.basename(filename).lower()
    for line in text.splitlines():
        low = line.lower().strip()
        h = re.match(r"^#+\s*(md5|sha1|sha256|sha512|b2|b3)", low)
        if h:
            algo_now = h.group(1)
            continue
        m = re.match(r"^([0-9a-f]{32,128})\s+\*?(\S+)$", low)
        if m and os.path.basename(m.group(2)) == base and algo_now in PREFER and DIGEST_LEN.get(len(m.group(1))) == algo_now:
            found.setdefault(algo_now, m.group(1))
    for a in PREFER:
        if a in found:
            return a, found[a]
    return parse_sums(text, filename) if not re.search(r"^#+\s*b[23]", text, flags=re.M | re.I) else None


def gh_latest(repo: str, asset_re: str | None = None) -> tuple[str, list[str]]:
    """(tag, matching asset names) of a repo's latest full release: the github.com redirect
    first (no rate limit), the REST API when the page cannot be read."""
    names: list[str] = []
    try:
        with _get(f"https://github.com/{repo}/releases/latest") as r:
            final = r.geturl()
        m = re.search(r"/releases/tag/([^/?#]+)$", final)
        if not m:
            raise RuntimeError("no release")
        tag = urllib.parse.unquote(m.group(1))
        if asset_re:
            html = _text(f"https://github.com/{repo}/releases/expanded_assets/{urllib.parse.quote(tag)}")
            names = list(dict.fromkeys(x.group(0) for x in re.finditer(asset_re, html)))
        return tag, names
    except (urllib.error.URLError, OSError, RuntimeError):
        try:
            j = json.loads(_text(f"https://api.github.com/repos/{repo}/releases/latest"))
        except (urllib.error.URLError, OSError, ValueError):
            raise RuntimeError(f"GitHub did not answer for {repo}.")
        names = [a["name"] for a in j.get("assets", []) if asset_re and re.fullmatch(asset_re, a.get("name", ""))]
        return j["tag_name"], names


def latest(entry: dict) -> dict:
    """{"version", "tag", "url", "sums": [...], "name"} for the newest release of an entry."""
    f = entry["find"]
    tag = asset = None
    if f["kind"] == "sf":
        rss = _text(f"https://sourceforge.net/projects/{f['project']}/rss?path={urllib.parse.quote(f['path'])}")
        vers = {m.group(1) for t in re.findall(r"<title><!\[CDATA\[(.*?)\]\]></title>", rss) for m in [re.search(f["re"], t)] if m}
        if not vers:
            raise RuntimeError(f"No release of {entry['name']} found on SourceForge.")
        v = max(vers, key=vkey)
    elif f["kind"] == "dir":
        vers = set(re.findall(f["re"], _text(f["url"])))
        if not vers:
            raise RuntimeError(f"No release of {entry['name']} found at {f['url']}.")
        v = max(vers, key=vkey)
    else:
        tag, names = gh_latest(f["repo"], f.get("asset"))
        v = tag[len(f.get("strip", "")):] if f.get("strip") and tag.startswith(f["strip"]) else tag
        if f.get("asset"):
            if not names:
                raise RuntimeError(f"The {entry['name']} release {tag} has no matching download.")
            if f.get("prefer"):
                rank = {k: i for i, k in enumerate(f["prefer"])}
                names.sort(key=lambda n: rank.get(re.search(f["asset"], n).group(1), 99))
            asset = names[0]
    fill = {"v": v, "vv": v.replace(".", ""), "tag": tag or v, "asset": asset or ""}
    url = entry["file"].format(**fill)
    return {"version": v, "tag": tag, "url": url, "name": os.path.basename(urllib.parse.urlparse(url).path),
            "sums": [s.format(**fill) for s in entry["sums"]]}


def find_checksum(rel: dict) -> tuple[str, str, str]:
    """(algorithm, digest, source URL) from the publisher's checksum files; refuse without one."""
    tried = []
    for u in rel["sums"]:
        try:
            txt = _text(u)
        except (urllib.error.URLError, OSError) as e:
            tried.append(f"{u} ({getattr(e, 'code', None) or getattr(e, 'reason', None) or e})")
            continue
        got = parse_sums_sections(txt, rel["name"])
        if got:
            return got[0], got[1], u
        tried.append(f"{u} (no checksum for {rel['name']})")
    raise RuntimeError("The publisher's checksum for " + rel["name"] + " could not be found, so DiskWorks will not use the download. Tried: " + "; ".join(tried))


def downloads_dir() -> str:
    for name in ("Downloads", "Documents"):
        d = os.path.join(os.path.expanduser("~"), name)
        if os.path.isdir(d):
            return os.path.join(d, "DiskWorks")
    return os.path.join(os.path.expanduser("~"), "DiskWorks downloads")


class Catalog:
    """Lookups and one download at a time, with progress for the UI (window process)."""

    def __init__(self, app):
        self.app = app
        self.found: dict[str, dict] = {}
        self.state: dict = {"running": False}
        self.cancel = threading.Event()
        self.thread: threading.Thread | None = None
        self.index_file = os.path.join(app.sd, "catalog.json")
        self.drive_check = lambda m: (_ for _ in ()).throw(RuntimeError("No drive."))   # set by ImageJobs

    def index(self) -> dict:
        try:
            with open(self.index_file, encoding="utf-8") as f:
                idx = json.load(f)
        except (OSError, ValueError):
            idx = {}
        return {k: v for k, v in idx.items() if os.path.isfile(v.get("path", ""))}

    def listing(self) -> dict:
        idx = self.index()
        return {"entries": [{k: e[k] for k in ("id", "name", "blurb", "licence", "home", "use")} | {"latest": self.found.get(e["id"]), "have": idx.get(e["id"])}
                            for e in CATALOG], "state": self.state, "dir": downloads_dir()}

    def entry(self, eid: str) -> dict:
        e = next((x for x in CATALOG if x["id"] == eid), None)
        if not e:
            raise RuntimeError("Unknown catalogue item.")
        return e

    def lookup(self, eid: str) -> dict:
        e = self.entry(eid)
        try:
            self.found[eid] = latest(e) | {"checked": time.time()}
        except (urllib.error.URLError, OSError) as ex:
            self.found[eid] = {"error": f"Could not reach {e['name']}'s download site: {getattr(ex, 'reason', None) or ex}"}
        except RuntimeError as ex:
            self.found[eid] = {"error": str(ex)}
        return self.found[eid]

    def fetch(self, eid: str, to_drive: str | None = None) -> dict:
        """Download + check into Downloads/DiskWorks, or with `to_drive` (a mounted Ventoy data
        partition, already checked by the caller) straight onto the stick."""
        if self.thread and self.thread.is_alive():
            raise RuntimeError("A download is already running.")
        e = self.entry(eid)
        rel = self.found.get(eid)
        if not rel or rel.get("error"):
            rel = self.lookup(eid)
        if rel.get("error"):
            raise RuntimeError(rel["error"])
        self.cancel.clear()
        if to_drive and "ventoy" not in e["use"]:
            raise RuntimeError(f"{e['name']} does not boot from a Ventoy drive; write it to a drive by itself instead.")
        self.state = {"running": True, "id": eid, "name": e["name"], "version": rel["version"], "file": rel["name"], "phase": "checksum",
                      "done": 0, "size": None, "error": None, "path": None, "drive": to_drive}
        self.thread = threading.Thread(target=self._fetch, args=(e, rel, to_drive), daemon=True, name="catalog-fetch")
        self.thread.start()
        return self.state

    def _fetch(self, e: dict, rel: dict, drive: str | None = None) -> None:
        # a plain ISO goes straight onto the stick; a zip is fetched locally and only the
        # checked image inside it is unpacked onto the stick
        direct = bool(drive) and not e.get("member")
        d = drive if direct else downloads_dir()
        tmp = None
        try:
            algo, want, src = find_checksum(rel)
            self.state.update({"phase": "download", "algo": algo, "sumSource": src})
            os.makedirs(d, exist_ok=True)
            dest = os.path.join(d, rel["name"])
            if direct and os.path.exists(dest):
                raise RuntimeError(f"{rel['name']} is already on the drive.")
            # hidden and not .iso while it is written: Ventoy never lists a half-written file
            tmp = os.path.join(d, "." + rel["name"] + ".dwpart") if direct else dest + ".part"
            h = hashlib.new(algo)
            with _get(rel["url"], timeout=60) as r, open(tmp, "wb") as f:
                self.state["size"] = int(r.headers.get("Content-Length") or 0) or None
                if direct and self.state["size"] and self.state["size"] > shutil.disk_usage(d).free:
                    raise RuntimeError(f"Not enough room on the drive: {rel['name']} needs {self.state['size'] / 2**30:.2f} GiB, "
                                       f"{shutil.disk_usage(d).free / 2**30:.2f} GiB is free.")
                while True:
                    if self.cancel.is_set():
                        raise RuntimeError("Cancelled.")
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    self.state["done"] += len(chunk)
                if direct:
                    self.state["phase"] = "flush"
                    f.flush()
                    os.fsync(f.fileno())
            if h.hexdigest() != want:
                raise RuntimeError(f"The download does not match {e['name']}'s published {algo.upper()} ({want[:16]}…); it was deleted.")
            os.replace(tmp, dest)
            tmp = None
            path = dest
            if e.get("member"):
                self.state["phase"] = "unpack"
                path = self._unpack(dest, e["member"], drive or d, sync=bool(drive))
            if drive:
                self.state.update({"phase": "done", "path": path})
                self.app.info(f"{e['name']} {rel['version']} downloaded onto the Ventoy drive and checked ({algo.upper()} from {src})")
                return
            idx = self.index()
            idx[e["id"]] = {"path": path, "version": rel["version"], "algo": algo, "digest": want, "source": rel["url"], "sumSource": src, "fetched": time.time()}
            with open(self.index_file, "w", encoding="utf-8") as f:
                json.dump(idx, f, indent=1)
            self.state.update({"phase": "done", "path": path})
            self.app.info(f"{e['name']} {rel['version']} downloaded and checked ({algo.upper()} from {src})")
        except Exception as ex:
            self.state.update({"phase": "error", "error": str(ex)})
            self.app.info(f"{e['name']} download failed: {ex}")
        finally:
            self.state["running"] = False
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def _unpack(self, zpath: str, member_re: str, d: str, sync: bool = False) -> str:
        with zipfile.ZipFile(zpath) as z:
            ms = [m for m in z.infolist() if re.search(member_re, m.filename, flags=re.I) and not m.is_dir()]
            if not ms:
                raise RuntimeError(f"{os.path.basename(zpath)} does not contain the expected image.")
            m = max(ms, key=lambda x: x.file_size)
            out = os.path.join(d, os.path.basename(m.filename))
            if sync and os.path.exists(out):
                raise RuntimeError(f"{os.path.basename(out)} is already on the drive.")
            part = os.path.join(d, "." + os.path.basename(out) + ".dwpart")
            try:
                with z.open(m) as src, open(part, "wb") as dst:     # zip's own CRC is checked at the end
                    while True:
                        if self.cancel.is_set():
                            raise RuntimeError("Cancelled.")
                        b = src.read(1 << 20)
                        if not b:
                            break
                        dst.write(b)
                    if sync:
                        dst.flush()
                        os.fsync(dst.fileno())
                os.replace(part, out)
            finally:
                if os.path.exists(part):
                    os.remove(part)
            return out

    # -- routes ---------------------------------------------------------------
    def handle_get(self, h, path: str, q: dict) -> bool:
        if path == "/api/catalog":
            h._json(self.listing())
            return True
        if path == "/api/catalog/state":
            h._json(self.state)
            return True
        return False

    def handle_post(self, h, path: str, body: dict) -> bool:
        if path == "/api/catalog/lookup":
            h._json(self.lookup(str(body.get("id") or "")))
            return True
        if path == "/api/catalog/fetch":
            drive = self.drive_check(str(body["drive"])) if body.get("drive") else None
            h._json(self.fetch(str(body.get("id") or ""), drive))
            return True
        if path == "/api/catalog/cancel":
            self.cancel.set()
            h._json({"ok": True})
            return True
        return False
