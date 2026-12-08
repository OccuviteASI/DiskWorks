"""The DiskWorks backup store: versioned snapshots with de-duplication, on any destination in
dw_backup_dest (a folder, SMB, SFTP, S3).  One store per backup job:

    config.json                   format, id, chunk size, encryption (the data key wrapped by the password)
    objects/ab/<id>               one chunk of file / drive data, compressed (zstd) and, when the store
                                  is encrypted, sealed with AES-256-GCM
    snapshots/<when>-<rnd>.snap   one version: every file / folder / drive image and its chunk list,
                                  encoded the same way
    snapshots/<when>-<rnd>.pin    present = the user locked this version (never removed by retention)
    lock.json                     who is writing now (another computer, or a backup still running)

A chunk's id is the SHA-256 of its plain bytes (encrypted store: HMAC-SHA256 with a key from the
password, so the names say nothing about the contents).  A chunk is stored once however many files
and versions use it: an unchanged file costs nothing (size + modified time match the last version,
it is not even read), a changed file only its changed 4 MiB chunks, a drive image only the parts of
the drive that changed.  An interrupted backup leaves chunks behind that the next one reuses.

Restore needs only the destination and, for an encrypted store, the password: any DiskWorks can
read it (Restore → Open a backup).
"""
from __future__ import annotations

import base64
import datetime as _dt
import fnmatch
import hashlib
import hmac
import json
import os
import secrets
import socket
import stat as _stat
import sys
import threading
import time
import zlib

try:  # Python 3.14
    from compression import zstd as _zstd
except ImportError:
    _zstd = None

IS_WIN = os.name == "nt"
FORMAT = 1
CHUNK = 4 * 2**20
MAGIC = b"DWB1"
F_ZSTD, F_ENC, F_ZLIB = 1, 2, 4
LOCK_STALE = 6 * 3600

DEFAULT_EXCLUDES = [
    "Thumbs.db", "desktop.ini", ".DS_Store", "~$*", "*.tmp", "$RECYCLE.BIN", "System Volume Information",
    ".Trash-*", ".Spotlight-V100", ".fseventsd", "pagefile.sys", "hiberfil.sys", "swapfile.sys", "DumpStack.log.tmp",
]


class WrongPassword(Exception):
    pass


class Locked(Exception):
    pass


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


class Repo:
    def __init__(self, dest, password: str | None = None, cache_dir: str | None = None):
        self.dest = dest
        self.cfg: dict | None = None
        self.enc_key: bytes | None = None
        self.id_key: bytes | None = None
        self.cache_dir = cache_dir
        self.known: set[str] | None = None
        self.known_lock = threading.Lock()
        self.inflight: set[str] = set()     # chunks another upload thread is writing right now
        self.password = password
        self.lock_token: str | None = None
        self.level = 3                      # zstd level for new chunks (the job's Compression setting)

    # -- open / create ----------------------------------------------------------------------
    def exists(self) -> bool:
        return self.dest.exists("config.json")

    def open(self) -> "Repo":
        try:
            self.cfg = json.loads(self.dest.get("config.json"))
        except FileNotFoundError:
            raise RuntimeError("There is no DiskWorks backup at this destination.")
        if self.cfg.get("diskworksBackup") != FORMAT:
            raise RuntimeError("This backup was made by a newer DiskWorks; update DiskWorks to read it.")
        enc = self.cfg.get("encryption")
        if enc:
            if not self.password:
                raise WrongPassword("This backup is encrypted; enter its password.")
            kek = _kdf(self.password, enc["kdf"])
            try:
                master = _aes_open(kek, base64.b64decode(enc["wrapped"]), b"diskworks-key")
            except Exception:
                raise WrongPassword("The password for this backup is wrong.")
            self.enc_key, self.id_key = master[:32], master[32:]
        return self

    def create(self, encrypt: bool) -> "Repo":
        if self.exists():
            return self.open()
        cfg = {"diskworksBackup": FORMAT, "id": secrets.token_hex(8), "created": now_iso(), "chunkSize": CHUNK,
               "compression": "zstd" if _zstd else "zlib", "encryption": None, "app": "DiskWorks"}
        if encrypt:
            if not self.password:
                raise RuntimeError("Enter a password for the encrypted backup.")
            _need_crypto()
            master = secrets.token_bytes(64)
            kdf = {"alg": "scrypt", "salt": base64.b64encode(secrets.token_bytes(16)).decode(), "n": 2**15, "r": 8, "p": 1}
            kek = _kdf(self.password, kdf)
            cfg["encryption"] = {"alg": "aes-256-gcm", "kdf": kdf,
                                 "wrapped": base64.b64encode(_aes_seal(kek, master, b"diskworks-key")).decode()}
            self.enc_key, self.id_key = master[:32], master[32:]
        self.dest.put("config.json", json.dumps(cfg, indent=1).encode())
        self.dest.put("README.txt", README.encode())
        self.cfg = cfg
        self.known = set()
        self._save_known()
        return self

    @property
    def encrypted(self) -> bool:
        return bool(self.cfg and self.cfg.get("encryption"))

    @property
    def rid(self) -> str:
        return self.cfg["id"] if self.cfg else ""

    # -- encoding -------------------------------------------------------------------------------
    def chunk_id(self, data: bytes) -> str:
        if self.id_key:
            return hmac.new(self.id_key, data, hashlib.sha256).hexdigest()
        return hashlib.sha256(data).hexdigest()

    def encode(self, data: bytes, aad: bytes) -> bytes:
        flags = 0
        body = data
        if len(data) >= 64:
            c = _zstd.compress(data, self.level) if _zstd else zlib.compress(data, 9 if self.level > 3 else 6)
            if len(c) < len(data) * 0.97:
                body = c
                flags |= F_ZSTD if _zstd else F_ZLIB
        if self.enc_key:
            body = _aes_seal(self.enc_key, body, aad)
            flags |= F_ENC
        return MAGIC + bytes([flags]) + body

    def decode(self, blob: bytes, aad: bytes) -> bytes:
        if blob[:4] != MAGIC:
            raise RuntimeError("damaged object (bad header)")
        flags, body = blob[4], blob[5:]
        if flags & F_ENC:
            if not self.enc_key:
                raise WrongPassword("encrypted object, no key")
            try:
                body = _aes_open(self.enc_key, body, aad)
            except Exception:
                raise RuntimeError("damaged object (authentication failed)")
        if flags & F_ZSTD:
            if not _zstd:
                raise RuntimeError("this build cannot read zstd data")
            body = _zstd.decompress(body)
        elif flags & F_ZLIB:
            body = zlib.decompress(body)
        return body

    @staticmethod
    def obj_rel(cid: str) -> str:
        return f"objects/{cid[:2]}/{cid}"

    # -- known chunks (a local cache of what the destination holds) -------------------------------
    def _known_path(self) -> str | None:
        return os.path.join(self.cache_dir, f"{self.rid}.known") if self.cache_dir and self.rid else None

    def load_known(self, force_list: bool = False) -> set[str]:
        p = self._known_path()
        if p and not force_list:
            try:
                if time.time() - os.path.getmtime(p) < 7 * 86400:
                    with open(p, encoding="ascii") as f:
                        self.known = set(f.read().split())
                    return self.known
            except OSError:
                pass
        self.known = {r.rsplit("/", 1)[-1] for r in self.dest.walk("objects")}
        self._save_known()
        return self.known

    def _save_known(self) -> None:
        p = self._known_path()
        if not p or self.known is None:
            return
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="ascii") as f:
            f.write("\n".join(sorted(self.known)))
        os.replace(tmp, p)

    def save_known(self) -> None:
        with self.known_lock:
            self._save_known()

    def has(self, cid: str) -> bool:
        if self.known is None:
            self.load_known()
        return cid in self.known

    def put_chunk(self, cid: str, data: bytes) -> int:
        """Store a chunk unless it is known; returns the bytes written (0 when it was there)."""
        if self.known is None:
            self.load_known()
        with self.known_lock:
            # the same chunk twice in one backup (duplicate files, empty regions): write it once.
            # Two writers of one name collide on Windows (a file being read back cannot be replaced).
            if cid in self.known or cid in self.inflight:
                return 0
            self.inflight.add(cid)
        try:
            blob = self.encode(data, cid.encode())
            self.dest.put(self.obj_rel(cid), blob)
            with self.known_lock:
                self.known.add(cid)
            return len(blob)
        finally:
            with self.known_lock:
                self.inflight.discard(cid)

    def get_chunk(self, cid: str) -> bytes:
        data = self.decode(self.dest.get(self.obj_rel(cid)), cid.encode())
        if self.chunk_id(data) != cid:
            raise RuntimeError(f"chunk {cid[:12]} is damaged (its contents do not match its id)")
        return data

    # -- snapshots ------------------------------------------------------------------------------------
    def snapshots(self) -> list[dict]:
        """[{id, ts, pinned}] newest first, from the file names (cheap)."""
        files = self.dest.walk("snapshots")
        pins = {f.rsplit("/", 1)[-1][:-4] for f in files if f.endswith(".pin")}
        out = []
        for f in files:
            name = f.rsplit("/", 1)[-1]
            if not name.endswith(".snap"):
                continue
            sid = name[:-5]
            ts = _sid_time(sid)
            if ts is None:
                continue
            out.append({"id": sid, "ts": ts, "pinned": sid in pins})
        out.sort(key=lambda s: (s["ts"], s["id"]), reverse=True)     # the id carries the milliseconds
        return out

    def write_snapshot(self, snap: dict) -> str:
        t = _dt.datetime.fromtimestamp(snap["ts"], _dt.timezone.utc)
        sid = t.strftime("%Y%m%dT%H%M%SZ") + "-%03d%s" % (t.microsecond // 1000, secrets.token_hex(2))
        snap["id"] = sid
        raw = json.dumps(snap, separators=(",", ":")).encode()
        self.dest.put(f"snapshots/{sid}.snap", self.encode(raw, b"snapshot"))
        info = {k: snap.get(k) for k in ("id", "ts", "time", "job", "host", "stats", "kind")}
        info["sources"] = [{k: v for k, v in src.items() if k in ("type", "path", "label", "size")} for src in snap.get("sources", [])]
        self.dest.put(f"snapshots/{sid}.info", self.encode(json.dumps(info).encode(), b"info"))
        return sid

    def read_info(self, sid: str) -> dict:
        try:
            return json.loads(self.decode(self.dest.get(f"snapshots/{sid}.info"), b"info"))
        except FileNotFoundError:
            snap = self.read_snapshot(sid)
            return {k: snap.get(k) for k in ("id", "ts", "time", "job", "host", "stats", "kind", "sources")}

    def read_snapshot(self, sid: str) -> dict:
        raw = self.decode(self.dest.get(f"snapshots/{sid}.snap"), b"snapshot")
        return json.loads(raw)

    def pin(self, sid: str, on: bool) -> None:
        if on:
            self.dest.put(f"snapshots/{sid}.pin", b"")
        else:
            self.dest.delete(f"snapshots/{sid}.pin")

    def delete_snapshot(self, sid: str) -> None:
        self.dest.delete(f"snapshots/{sid}.snap")
        self.dest.delete(f"snapshots/{sid}.info")
        self.dest.delete(f"snapshots/{sid}.pin")

    def usage(self) -> int:
        """Bytes this backup takes at the destination (its data and its version lists)."""
        return self.dest.usage("objects") + self.dest.usage("snapshots")

    # -- writer lock ------------------------------------------------------------------------------------
    def lock(self, what: str) -> None:
        me = {"host": socket.gethostname(), "pid": os.getpid(), "time": time.time(), "what": what,
              "token": secrets.token_hex(6)}
        try:
            cur = json.loads(self.dest.get("lock.json"))
        except FileNotFoundError:
            cur = None
        except (ValueError, OSError):
            cur = None
        if cur and time.time() - float(cur.get("time") or 0) < LOCK_STALE:
            same = cur.get("host") == me["host"]
            if not (same and not _pid_alive(int(cur.get("pid") or 0))) and not (same and cur.get("pid") == me["pid"]):
                when = time.strftime("%H:%M", time.localtime(float(cur.get("time") or 0)))
                raise Locked(f"{cur.get('host')} is using this backup ({cur.get('what') or 'backing up'} since {when}).")
        self.dest.put("lock.json", json.dumps(me).encode())
        self.lock_token = me["token"]
        self._lock_rec = me

    def touch_lock(self) -> None:
        if self.lock_token:
            self._lock_rec["time"] = time.time()
            try:
                self.dest.put("lock.json", json.dumps(self._lock_rec).encode())
            except Exception:
                pass

    def unlock(self) -> None:
        if not self.lock_token:
            return
        try:
            cur = json.loads(self.dest.get("lock.json"))
            if cur.get("token") == self.lock_token:
                self.dest.delete("lock.json")
        except Exception:
            pass
        self.lock_token = None

    # -- garbage collection -----------------------------------------------------------------------------
    def gc(self, progress=None, cancel=None) -> dict:
        """Remove chunks no version uses (after versions were deleted, or left by an interrupted backup)."""
        used: set[str] = set()
        snaps = self.snapshots()
        for i, s in enumerate(snaps):
            if cancel and cancel():
                return {"removed": 0, "cancelled": True}
            snap = self.read_snapshot(s["id"])
            for e in snap.get("entries", []):
                if len(e) > 6 and e[6]:
                    used.update(e[6])
            if progress:
                progress(f"Checking version {i + 1} of {len(snaps)}")
        present = self.dest.walk("objects")
        removed = 0
        for rel in present:
            if cancel and cancel():
                break
            cid = rel.rsplit("/", 1)[-1]
            if cid not in used:
                self.dest.delete(rel)
                removed += 1
                if progress and removed % 200 == 0:
                    progress(f"Removed {removed} unused chunks")
        self.known = {r.rsplit("/", 1)[-1] for r in present} & used
        self.save_known()
        return {"removed": removed, "kept": len(self.known)}


README = """This folder is a DiskWorks backup (versioned, de-duplicated).

The files here are not usable on their own: open DiskWorks, go to Backup, and choose
"Open a backup" to browse the versions and restore files, folders or drive images.
Do not change or delete the files in this folder by hand.
"""


# -- crypto helpers ------------------------------------------------------------------------------------
def _need_crypto():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
    except ImportError:
        raise RuntimeError("This build cannot encrypt (the cryptography package is missing).")


def _kdf(password: str, kdf: dict) -> bytes:
    if kdf.get("alg") != "scrypt":
        raise RuntimeError("unknown key derivation")
    return hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(kdf["salt"]), n=int(kdf["n"]), r=int(kdf["r"]),
                          p=int(kdf["p"]), maxmem=256 * 2**20, dklen=32)


def _aes_seal(key: bytes, data: bytes, aad: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, data, aad)


def _aes_open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(key).decrypt(blob[:12], blob[12:], aad)


def _sid_time(sid: str) -> float | None:
    try:
        return _dt.datetime.strptime(sid[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=_dt.timezone.utc).timestamp()
    except ValueError:
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WIN:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# -- retention ------------------------------------------------------------------------------------------
def retention_plan(snaps: list[dict], policy: dict, now: float | None = None) -> tuple[list[str], list[str]]:
    """Thinning of old versions.  snaps: [{id, ts, pinned}].  policy:
         hours  - keep every version for this many hours               (default 24)
         days   - one per day for this many days                       (default 30)
         weeks  - one per week for this many weeks; -1 = forever       (default 52; the app's default: forever)
         months - one per month for this many months; -1 = forever     (default 0)
         maxVersions - never more than this many (0 = no limit; locked versions do not count)
       The newest version and locked ones are always kept.  Returns (keep_ids, delete_ids)."""
    now = now or time.time()
    s = sorted(snaps, key=lambda x: (x["ts"], x["id"]), reverse=True)
    if not s:
        return [], []
    keep: set[str] = {s[0]["id"]} | {x["id"] for x in s if x.get("pinned")}
    hours = int(policy.get("hours", 24)) * 3600
    keep |= {x["id"] for x in s if now - x["ts"] <= hours}
    tiers = [
        (int(policy.get("days", 30)) * 86400, lambda t: time.strftime("%Y-%m-%d", time.localtime(t))),
        (10**12 if int(policy.get("weeks", 52)) < 0 else int(policy.get("weeks", 52)) * 7 * 86400,
         lambda t: "%d-%02d" % _dt.date.fromtimestamp(t).isocalendar()[:2]),
    ]
    months = int(policy.get("months", 0))
    if months:
        tiers.append((10**12 if months < 0 else months * 31 * 86400, lambda t: time.strftime("%Y-%m", time.localtime(t))))
    for window, bucket in tiers:
        seen = set()
        for x in s:
            if now - x["ts"] > window:
                continue
            b = bucket(x["ts"])
            if b not in seen:
                seen.add(b)
                keep.add(x["id"])
    mx = int(policy.get("maxVersions", 0) or 0)
    if mx > 0:
        unpinned = [x["id"] for x in s if x["id"] in keep and not x.get("pinned")]
        for sid in unpinned[mx:]:
            if sid != s[0]["id"]:
                keep.discard(sid)
    k = [x["id"] for x in s if x["id"] in keep]
    d = [x["id"] for x in s if x["id"] not in keep]
    return k, d


# -- exclusions ------------------------------------------------------------------------------------------
class Excluder:
    """Patterns without '/' match a file or folder name anywhere; with '/' they match the path from the
    source's top (e.g. 'Videos/*.mkv').  A full path (C:\\Users\\me\\big.iso, \\\\nas\\share\\x, /home/me/x;
    0.9.5, what the Browse buttons add) is that one file or folder, literally, unless it has * or ?.
    Case-insensitive on Windows and macOS."""

    def __init__(self, patterns: list[str]):
        import re
        self.fold = IS_WIN or sys.platform == "darwin"
        raw = [p.strip().replace("\\", "/") for p in patterns if p and p.strip() and not p.strip().startswith("#")]
        full = [p for p in raw if re.match(r"^[A-Za-z]:/", p) or p.startswith("//") or (not IS_WIN and p.startswith("/"))]
        # a drive-letter or \\\\server path is only ever a full path; '/x/y' on Linux and macOS was always also read from a source's top
        pats = [p.strip("/") for p in raw if not (re.match(r"^[A-Za-z]:/", p) or p.startswith("//"))]
        full = [p.rstrip("/") or "/" for p in full]
        if self.fold:
            pats = [p.lower() for p in pats]
            full = [p.lower() for p in full]
        pats = [p for p in pats if p]
        self.names = [p for p in pats if "/" not in p]
        self.paths = [p for p in pats if "/" in p]
        self.full_exact = {p for p in full if "*" not in p and "?" not in p}
        self.full_glob = [p for p in full if "*" in p or "?" in p]

    def __call__(self, rel: str, name: str, full: str | None = None) -> bool:
        if self.fold:
            rel, name = rel.lower(), name.lower()
        if any(fnmatch.fnmatchcase(name, p) for p in self.names) or any(fnmatch.fnmatchcase(rel, p) for p in self.paths):
            return True
        if full and (self.full_exact or self.full_glob):
            f = full.replace("\\", "/").rstrip("/")
            if self.fold:
                f = f.lower()
            return f in self.full_exact or any(fnmatch.fnmatchcase(f, p) for p in self.full_glob)
        return False
