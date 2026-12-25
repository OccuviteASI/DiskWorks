"""Backup: saved jobs that copy files, folders, whole drives' files or drive images into a versioned
store (dw_backup_repo) on a folder / other drive / SMB share / SFTP server / S3 bucket
(dw_backup_dest), on a schedule (hourly / daily / weekly), when a drive is connected, or on demand;
thinning of old versions (hourly, daily, weekly); restore of anything from any version.

Runs in the window process with the user's own rights (drive images read the disk through the
elevated helper, so they need Unlock).  One task at a time (backup, restore, check, delete version);
more wait in a queue.  Jobs live in <state>/backup-jobs.json (only the user can read it; saved
passwords are protected with DPAPI on Windows).
"""
from __future__ import annotations

import base64
import concurrent.futures as cf
import copy
import datetime as _dt
import json
import os
import re
import secrets
import socket
import stat as _stat
import sys
import threading
import time

import dw_backup_dest as bd
import dw_backup_repo as br

IS_WIN = os.name == "nt"
FIRST_RUN_DELAY = 180     # a new backup starts by itself three minutes after it is created
CONNECT_GAP = 3600          # a drive connected again within an hour of the last backup does not start another
RETRY_AFTER = 900           # a failed scheduled backup is tried again after 15 minutes
# the defaults: every backup for 24 hours, daily ones for a month, weekly ones for as long as there is room
# Compression of new data: zstd level. Measured on code / programs: 3 -> 23-33 % of the size at ~200 MB/s
# per core, 9 -> 20-30 % at ~55 MB/s, 19 -> 18-27 % at ~2 MB/s (uploads run on several threads)
COMPRESSION = {"standard": 3, "smaller": 9, "smallest": 19}
DEFAULT_POLICY = {"hours": 24, "days": 30, "weeks": -1, "months": 0, "maxVersions": 0}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def store_name(name: str) -> str:
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name).strip(" .") or "Backup"
    return f"DiskWorks Backup - {n[:60]}"


# -- volumes: a path on a drive whose letter / mount point can change ----------------------------------
def volume_roots(inv: dict) -> list[dict]:
    out = []
    for d in inv.get("disks", []):
        for p in d.get("partitions", []):
            roots = []
            if p.get("letter"):
                roots.append(f"{p['letter']}:\\")
            roots += [m for m in (p.get("mountpoints") or []) if not m.endswith(":\\")]
            key = p.get("uuid") or p.get("guid") or (f"{d.get('serial')}#{p.get('number')}" if d.get("serial") else None)
            for r in roots:
                out.append({"root": r, "key": key, "label": p.get("label") or "", "disk": d.get("name"), "model": d.get("model") or "",
                            "removable": bool(d.get("removable") or d.get("hotplug") or d.get("bus") == "USB"),
                            "fs": p.get("fs"), "size": p.get("volSize") or p.get("size"), "free": p.get("free"),
                            "system": bool(d.get("system") or d.get("boot"))})
    return out


def _norm(p: str) -> str:
    p = os.path.normpath(p)
    return p.lower() if IS_WIN else p


def volume_of(path: str, roots: list[dict]) -> dict | None:
    best = None
    np = _norm(path)
    for r in roots:
        nr = _norm(r["root"])
        if np == nr or np.startswith(nr.rstrip("\\/") + os.sep) or nr in ("/", "\\") and np.startswith(nr):
            if r.get("key") and (best is None or len(nr) > len(_norm(best["root"]))):
                best = r
    if best is None:
        return None
    rel = os.path.relpath(os.path.normpath(path), os.path.normpath(best["root"]))
    return {"key": best["key"], "label": best["label"], "rel": "" if rel == "." else rel, "removable": best["removable"]}


def resolve_path(path: str, vol: dict | None, roots: list[dict]) -> str | None:
    """Where the path is now: the same volume (by id) at its current letter / mount point."""
    if vol and vol.get("key"):
        for r in roots:
            if r.get("key") == vol["key"]:
                if not os.path.isdir(r["root"]):
                    return None         # listed, but gone since the drive list was read (unplugged)
                return os.path.join(r["root"], vol["rel"]) if vol.get("rel") else r["root"]
        # that drive is not attached: never fall back to the path itself (on Linux / macOS an empty
        # mount-point folder would take the backup onto the system drive); only when the drive list
        # itself is unavailable is the path trusted
        return None if roots else (path if os.path.isdir(path) else None)
    return _reachable(path)


def mount_signature() -> str:
    """A cheap fingerprint of the attached drives, read every 20 s so a plugged / unplugged drive is
    noticed while DiskWorks sits in the tray (the full drive list is only refreshed while a window
    is watching). Windows: the drive-letter bitmask; Linux: /proc/self/mounts; macOS: /Volumes."""
    try:
        if IS_WIN:
            import ctypes
            return str(ctypes.windll.kernel32.GetLogicalDrives())
        if sys.platform == "darwin":
            return "|".join(sorted(os.listdir("/Volumes")))
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as f:
            return "|".join(sorted(line.split()[1] for line in f if line.split()[:1] and line.split()[0].startswith("/dev/")))
    except Exception:
        return ""


def _reachable(path: str) -> str | None:
    """The folder, or where it will be created (its parent exists)."""
    if os.path.isdir(path) or os.path.isdir(os.path.dirname(os.path.normpath(path))):
        return path
    return None


# -- schedule --------------------------------------------------------------------------------------------
def next_due(job: dict, now: float | None = None) -> float | None:
    """When the job should next run (may be in the past = overdue: the computer was off or asleep)."""
    sch = job.get("schedule") or {}
    freq = sch.get("freq") or "manual"
    st = job.get("state") or {}
    last = st.get("lastSuccess")
    if freq != "manual" and not last and not st.get("lastRun") and job.get("firstRunAt"):
        return float(job["firstRunAt"])          # the first backup of a new job
    # a cancelled backup counts as this round done: the next one waits for its scheduled time
    if st.get("lastCancel") and float(st["lastCancel"]) > float(last or 0):
        last = float(st["lastCancel"])
    anchor = last or job.get("created") or time.time()
    if freq == "hourly":
        every = max(1, int(sch.get("every") or 1)) * 3600
        due = (last + every - 60) if last else anchor
    elif freq in ("daily", "weekly"):
        hh, mm = (int(x) for x in (str(sch.get("at") or "12:00") + ":0").split(":")[:2])
        t = _dt.datetime.fromtimestamp(anchor).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if t.timestamp() <= anchor:
            t += _dt.timedelta(days=1)
        if freq == "weekly":
            wd = int(sch.get("day") or 0) % 7
            while t.weekday() != wd:
                t += _dt.timedelta(days=1)
        due = t.timestamp()
    else:
        return None
    if st.get("lastError") and st.get("lastRun") and (not last or st["lastRun"] > last):
        due = max(due, st["lastRun"] + RETRY_AFTER)
    return due


def schedule_text(job: dict) -> str:
    sch = job.get("schedule") or {}
    f = sch.get("freq") or "manual"
    if f == "hourly":
        n = int(sch.get("every") or 1)
        s = "Every hour" if n == 1 else f"Every {n} hours"
    elif f == "daily":
        s = f"Daily at {sch.get('at') or '12:00'}"
    elif f == "weekly":
        s = f"Weekly, {WEEKDAYS[int(sch.get('day') or 0) % 7]} at {sch.get('at') or '12:00'}"
    else:
        s = "Manual"
    if sch.get("onConnect") and ((job.get("dest") or {}).get("vol") or {}).get("removable"):
        s += " · when the drive is connected"
    return s


# -- the service -----------------------------------------------------------------------------------------
class Backup:
    def __init__(self, app):
        self.app = app
        self.file = os.path.join(app.sd, "backup-jobs.json")
        self.cache_dir = os.path.join(app.sd, "backup-cache")
        self.events = app.log.__class__(3000)
        self.lock = threading.RLock()
        self.removed: list[dict] = []          # jobs removed with their data kept (Add back)
        self.jobs: list[dict] = self._load()
        self.queue: list[dict] = []
        self.qcv = threading.Condition(self.lock)
        self.cancel_flag = threading.Event()
        self.state: dict = {"running": False}
        self.opened: dict[str, dict] = {}       # handle -> {"repo", "dest", "label", "snaps", "info"}
        self.snap_cache: dict[tuple, dict] = {}
        self.avail: dict[str, bool] = {}
        threading.Thread(target=self._worker, daemon=True, name="backup-worker").start()
        threading.Thread(target=self._scheduler, daemon=True, name="backup-schedule").start()
        threading.Thread(target=self._tooltip_loop, daemon=True, name="backup-tooltip").start()

    # -- job file ----------------------------------------------------------------------------------
    def _load(self) -> list[dict]:
        try:
            with open(self.file, encoding="utf-8") as f:
                data = json.load(f)
            jobs = [j for j in data.get("jobs", []) if isinstance(j, dict) and j.get("id")]
            self.removed = [j for j in data.get("removed", []) if isinstance(j, dict) and j.get("id")]
            for j in jobs + self.removed:
                # 0.8.17: a backup is named after what it backs up; the automatic "Source → Destination" names lose the arrow
                if not j.get("named") and " → " in str(j.get("name") or ""):
                    j["name"] = j["name"].split(" → ")[0].strip() or j["name"]
                    j["named"] = True
            if int(data.get("version") or 1) < 2:
                # 0.8.5 set "Smaller" on every job it saved without being asked; 0.8.6 defaults to Standard
                for j in jobs:
                    if j.get("compression") == "smaller":
                        j["compression"] = "standard"
            return jobs
        except (OSError, ValueError):
            return []

    def _save(self) -> None:
        with self.lock:
            tmp = self.file + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 2, "jobs": self.jobs, "removed": self.removed[-30:]}, f, indent=1)
            os.replace(tmp, self.file)
            try:
                os.chmod(self.file, 0o600)
            except OSError:
                pass

    def job(self, jid: str) -> dict:
        for j in self.jobs:
            if j["id"] == jid:
                return j
        raise RuntimeError("That backup job no longer exists.")

    def public(self, j: dict) -> dict:
        out = copy.deepcopy(j)
        out["hasSecret"] = bool(out.pop("secret", None))
        out["hasPassword"] = bool(out.pop("password", None))
        out["destText"] = bd.describe(j.get("dest") or {})
        out["scheduleText"] = schedule_text(j)
        out["nextDue"] = next_due(j) if j.get("enabled", True) else None
        out["destAvailable"] = self.avail.get(j["id"])
        out["queued"] = any(t.get("job") == j["id"] for t in self.queue)
        out["liveSpace"] = self._live_space(j)
        return out

    def _live_space(self, j: dict) -> dict | None:
        """used / free / total of the destination drive now (folder destinations that are attached)."""
        d = j.get("dest") or {}
        if (d.get("kind") or "folder") != "folder":
            return None
        p = resolve_path(d.get("path") or "", d.get("vol"), self._roots())
        if not p:
            return None
        import shutil
        while p and not os.path.isdir(p):
            q = os.path.dirname(p)
            if q == p:
                return None
            p = q
        try:
            u = shutil.disk_usage(p)
            return {"total": u.total, "used": u.total - u.free, "free": u.free}
        except OSError:
            return None

    # -- routes --------------------------------------------------------------------------------------
    def handle_get(self, h, path: str, q: dict) -> bool:
        if path == "/api/backup/jobs":
            h._json(self.overview())
            return True
        if path == "/api/backup/imagestream":
            self._serve_image(h, q.get("t", [""])[0])
            return True
        if path == "/api/backup/events":
            since = int(q.get("since", ["0"])[0])
            h._json({"events": self.events.since(since), "seq": self.events.seq, "state": self.state,
                     "queue": [self._task_text(t) for t in self.queue]})
            return True
        return False

    def handle_post(self, h, path: str, b: dict) -> bool:
        routes = {
            "/api/backup/save": lambda: self.save(b),
            "/api/backup/delete": lambda: self.delete_job(str(b.get("id"))),
            "/api/backup/run": lambda: self.enqueue({"kind": "backup", "job": str(b.get("id")), "why": "now"}),
            "/api/backup/cancel": lambda: self.cancel(),
            "/api/backup/test": lambda: self.test(b),
            "/api/backup/open": lambda: self.open_store(b),
            "/api/backup/versions": lambda: self.versions(str(b.get("handle")), bool(b.get("refresh"))),
            "/api/backup/browse": lambda: self.browse(str(b.get("handle")), str(b.get("sid")), int(b.get("src") or 0), str(b.get("path") or "")),
            "/api/backup/restore": lambda: self.enqueue({"kind": "restore", "handle": str(b.get("handle")), "sid": str(b.get("sid")),
                                                         "items": b.get("items") or [], "target": str(b.get("target") or "original"),
                                                         "conflict": str(b.get("conflict") or "rename")}),
            "/api/backup/snap/install": lambda: self.snap_install(),
            "/api/backup/snap/remove": lambda: self.snap_remove(),
            "/api/backup/snap/method": lambda: self.snap_method([str(x) for x in (b.get("paths") or [])][:40]),
            "/api/backup/restoredisk": lambda: self.restore_disk(b, h.server.server_address[1]),
            "/api/backup/pin": lambda: self.pin(str(b.get("handle")), str(b.get("sid")), bool(b.get("on"))),
            "/api/backup/destroy": lambda: self.destroy(str(b.get("id"))),
            "/api/backup/readd": lambda: self.readd(str(b.get("id"))),
            "/api/backup/enable": lambda: self.set_enabled(str(b.get("id")), bool(b.get("on"))),
            "/api/backup/forgetremoved": lambda: self.forget_removed(str(b.get("id"))),
            "/api/backup/adopt": lambda: self.adopt(str(b.get("handle")), str(b.get("name") or "")),
            "/api/backup/forget": lambda: self.enqueue({"kind": "forget", "handle": str(b.get("handle")), "sids": [str(s) for s in b.get("sids") or []]}),
            "/api/backup/check": lambda: self.enqueue({"kind": "check", "handle": str(b.get("handle")), "full": bool(b.get("full"))}),
            "/api/backup/pick": lambda: self.pick(str(b.get("what") or "folder")),
            "/api/backup/forgetkey": lambda: {"ok": bd.forget_host_key(self.app.sd, str(b.get("host") or ""), int(b.get("port") or 22))},
            "/api/backup/close": lambda: self.close_store(str(b.get("handle"))),
        }
        fn = routes.get(path)
        if not fn:
            return False
        try:
            h._json(fn())
        except br.WrongPassword as e:
            h._json({"error": str(e), "needPassword": True})
        except (RuntimeError, ValueError, OSError, br.Locked) as e:
            h._json({"error": str(e)})
        return True

    def overview(self) -> dict:
        roots = self._roots()
        sources = [{"root": r["root"], "label": r["label"], "disk": r["disk"], "fs": r["fs"], "size": r["size"], "free": r["free"],
                    "removable": r["removable"], "system": r["system"]} for r in roots]
        home = os.path.expanduser("~")
        places = [{"path": home, "label": "Home folder"}]
        for n in ("Documents", "Desktop", "Pictures", "Music", "Videos", "Downloads", "OneDrive"):
            p = os.path.join(home, n)
            if os.path.isdir(p):
                places.append({"path": p, "label": n})
        for n, label in (("Dropbox", "Dropbox"), ("Google Drive", "Google Drive"), ("iCloudDrive", "iCloud Drive")):
            p = os.path.join(home, n)
            if os.path.isdir(p):
                places.append({"path": p, "label": label})
        disks = []
        try:
            for d in self.app.current_inventory().get("disks", []):
                disks.append({"id": d["id"], "name": d["name"], "model": d.get("model"), "serial": d.get("serial"), "size": d.get("size"),
                              "system": bool(d.get("system") or d.get("boot")),
                              "partitions": [{"id": p["id"], "number": p.get("number"), "label": p.get("label"), "fs": p.get("fs"),
                                              "size": p.get("size"), "letter": p.get("letter")} for p in d.get("partitions", [])]})
        except RuntimeError:
            pass
        auto = None
        try:
            import dw_autostart
            auto = dw_autostart.status()
        except Exception:
            pass
        with self.lock:
            jobs = [self.public(j) for j in self.jobs]
        return {"jobs": jobs, "state": self.state, "volumes": sources, "places": places, "disks": disks,
                "autostart": auto, "helper": bool(self.app.helper_ready()), "excludes": br.DEFAULT_EXCLUDES,
                "snap": self.snap_state(),
                "opened": [{"handle": k, "label": v["label"]} for k, v in self.opened.items() if k.startswith("open:")],
                "removed": [{"id": r["id"], "name": r["name"], "destText": bd.describe(r.get("dest") or {}), "removedAt": r.get("removedAt"),
                             "versions": (r.get("state") or {}).get("versions"), "sources": [s.get("label") or s.get("path") for s in r.get("sources", [])]}
                            for r in reversed(self.removed)],
                "crypto": _has_crypto(), "smb": _has("smbclient"), "sftp": _has("paramiko")}

    # -- jobs ---------------------------------------------------------------------------------------
    def save(self, b: dict) -> dict:
        j = b.get("job") or {}
        name = str(j.get("name") or "").strip()
        if not name:
            raise RuntimeError("Give the backup a name.")
        srcs = []
        roots = self._roots()
        for s in j.get("sources") or []:
            t = s.get("type") or "path"
            if t == "path":
                p = str(s.get("path") or "").strip()
                if not p:
                    continue
                p = os.path.abspath(os.path.expanduser(p))
                if not os.path.exists(p):
                    raise RuntimeError(f"{p} does not exist.")
                srcs.append({"type": "path", "path": p, "vol": volume_of(p, roots), "label": s.get("label") or _label_of(p)})
            elif t == "image":
                srcs.append({k: s.get(k) for k in ("type", "disk", "part", "serial", "model", "size", "number", "label", "partNumber")})
        if not srcs:
            raise RuntimeError("Add at least one file, folder or drive to back up.")
        dest = dict(j.get("dest") or {})
        kind = dest.get("kind") or "folder"
        if kind not in bd.KINDS:
            raise RuntimeError("Choose a destination.")
        if kind == "folder":
            p = str(dest.get("path") or "").strip()
            if not p:
                raise RuntimeError("Choose the destination folder or drive.")
            dest["path"] = os.path.abspath(os.path.expanduser(p))
            dest["vol"] = volume_of(dest["path"], roots)
            for s in srcs:
                if s["type"] == "path" and os.path.isdir(s["path"]) and _norm(s["path"]) == _norm(dest["path"]):
                    raise RuntimeError("The destination cannot be the same folder as a source.")
        with self.lock:
            old = None
            if j.get("id"):
                old = self.job(str(j["id"]))
            nj = {
                "id": old["id"] if old else secrets.token_hex(5), "name": name, "named": True,
                "created": old["created"] if old else time.time(),
                "store": old["store"] if old else store_name(name),
                "enabled": bool(j.get("enabled", True)),
                "sources": srcs, "dest": {k: v for k, v in dest.items() if k not in ("secret",)},
                "excludes": [str(x) for x in (j.get("excludes") or []) if str(x).strip()][:500],
                "schedule": {"freq": (j.get("schedule") or {}).get("freq") or "hourly",
                             "every": int((j.get("schedule") or {}).get("every") or 1),
                             "at": str((j.get("schedule") or {}).get("at") or "12:00")[:5],
                             "day": int((j.get("schedule") or {}).get("day") or 0) % 7,
                             "onConnect": bool((j.get("schedule") or {}).get("onConnect"))},
                "retention": {k: int((j.get("retention") or {}).get(k, v)) for k, v in DEFAULT_POLICY.items()},
                "encrypt": bool(j.get("encrypt")) if not old else bool(old.get("encrypt")),
                "verify": bool(j.get("verify", True)),
                "notify": bool(j.get("notify", True)),
                "snapshot": bool(j.get("snapshot")),
                "thinWhenFull": bool(j.get("thinWhenFull", True)),
                "maxBytes": max(0, int(j.get("maxBytes") or 0)),
                "compression": j.get("compression") if j.get("compression") in COMPRESSION else "standard",
                "state": old.get("state", {}) if old else {},
                "firstRunAt": old.get("firstRunAt") if old else time.time() + FIRST_RUN_DELAY,
            }
            if old and bool(j.get("encrypt")) != bool(old.get("encrypt")) and old.get("state", {}).get("versions"):
                raise RuntimeError("Encryption cannot be switched on or off for an existing backup; make a new backup job instead.")
            if old and not old.get("state", {}).get("versions"):
                nj["encrypt"] = bool(j.get("encrypt"))
            sec = j.get("secret")
            nj["secret"] = bd.protect(str(sec)) if sec else (old.get("secret", "") if old else "")
            pw = j.get("password")
            nj["password"] = bd.protect(str(pw)) if pw else (old.get("password", "") if old else "")
            if nj["encrypt"] and not nj["password"]:
                raise RuntimeError("Enter the password for the encrypted backup (DiskWorks remembers it so scheduled backups can run).")
            if old:
                self.jobs[self.jobs.index(old)] = nj
                self.opened.pop("job:" + nj["id"], None)
            else:
                self.jobs.append(nj)
            self._save()
        self._ev("info", f"Settings saved ({bd.describe(nj['dest'])}, {schedule_text(nj).lower()})", job=nj["id"])
        return {"ok": True, "job": self.public(nj)}

    def destroy(self, jid: str) -> dict:
        """Stop this backup if it runs, then delete all its data at the destination and the job (a task)."""
        with self.qcv:
            self.job(jid)
            self.queue = [t for t in self.queue if t.get("job") != jid and t.get("handle") != "job:" + jid]
            if self.state.get("running") and (self.state.get("job") == jid):
                self.cancel_flag.set()
            self.queue.insert(0, {"kind": "destroy", "job": jid, "queuedAt": time.time()})
            self.qcv.notify_all()
        return {"ok": True}

    def _t_destroy(self, task: dict) -> None:
        j = self.job(task["job"])
        self.events.clear()
        self.state = {"running": True, "kind": "destroy", "job": j["id"], "name": j["name"], "phase": "Connecting",
                      "started": time.time(), "files": 0, "filesTotal": 0, "bytes": 0, "bytesTotal": 0, "uploaded": 0, "current": ""}
        try:
            dest = bd.open_dest(self._dest_cfg(j), bd.unprotect(j.get("secret", "")), self.app.sd)
        except Exception as e:
            self._ev("error", f"{j['name']}: nothing was deleted: {e} Connect it and try again, or use Remove this backup job to keep the data.")
            return
        try:
            removed = 0
            rid = None
            if dest.exists("config.json"):            # only ever delete a DiskWorks backup folder
                try:
                    rid = json.loads(dest.get("config.json")).get("id")
                except Exception:
                    pass
                self._progress(phase="Listing the backup's files")
                files = dest.all_files()
                self._progress(phase="Deleting the backup", filesTotal=len(files))
                # the version lists first: a half-deleted backup then holds no versions that point at missing data
                files.sort(key=lambda r: (not r.startswith("snapshots/"), r == "config.json", r))
                for i, rel in enumerate(files):
                    if self._cancelled():
                        self._ev("warn", f"{j['name']}: deleting stopped after {removed:,} of {len(files):,} files; the backup job is kept.")
                        return
                    dest.delete(rel)
                    removed += 1
                    if i % 50 == 0:
                        self._progress(files=removed, current=rel)
                dest.remove_root()
            with self.lock:
                self.jobs = [x for x in self.jobs if x["id"] != j["id"]]
                self.opened.pop("job:" + j["id"], None)
                self._save()
            if rid:
                try:
                    os.remove(os.path.join(self.cache_dir, f"{rid}.known"))
                except OSError:
                    pass
            self._ev("done", f"Deleted the backup “{j['name']}” ({removed:,} files at the destination) and its job.")
            self.app.info(f"Backup deleted: {j['name']} ({removed} files)")
        except Exception as e:
            self._ev("error", f"{j['name']}: deleting failed after {removed:,} files: {e}")
        finally:
            try:
                dest.close()
            except Exception:
                pass

    def delete_job(self, jid: str) -> dict:
        with self.lock:
            j = self.job(jid)
            if self.state.get("running") and self.state.get("job") == jid:
                raise RuntimeError("This backup is running; cancel it first.")
            self.queue = [t for t in self.queue if t.get("job") != jid]
            self.jobs.remove(j)
            self.opened.pop("job:" + jid, None)
            self.removed = [x for x in self.removed if x["id"] != jid] + [{**j, "removedAt": time.time()}]
            self._save()
        return {"ok": True, "kept": bd.describe(bd.sub(j["dest"], j["store"]))}

    def readd(self, jid: str) -> dict:
        """Add back a backup that was removed with its data kept: the same job, settings and history."""
        with self.lock:
            j = next((x for x in self.removed if x["id"] == jid), None)
            if not j:
                raise RuntimeError("That removed backup is not in the list any more.")
            self.removed.remove(j)
            j = {k: v for k, v in j.items() if k != "removedAt"}
            if any(x["id"] == j["id"] for x in self.jobs):
                j["id"] = secrets.token_hex(5)
            self.jobs.append(j)
            self._save()
        self._ev("info", "Added back (removed earlier with its data kept)", job=j["id"])
        return {"ok": True, "job": self.public(j)}

    def set_enabled(self, jid: str, on: bool) -> dict:
        """Pause / resume a backup's schedule (Back up now keeps working)."""
        with self.lock:
            j = self.job(jid)
            j["enabled"] = bool(on)
            self._save()
        return {"ok": True, "enabled": j["enabled"]}

    def forget_removed(self, jid: str) -> dict:
        with self.lock:
            self.removed = [x for x in self.removed if x["id"] != jid]
            self._save()
        return {"ok": True}

    def adopt(self, handle: str, name: str = "") -> dict:
        """Make a backup opened with Open a backup into a backup job of this computer: it continues in the
        same backup folder (its versions stay), backing up what its newest version backed up."""
        o = self.opened.get(handle)
        if not o or not o.get("cfg"):
            raise RuntimeError("Open the backup again first.")
        repo = o["repo"]
        cfg = dict(o["cfg"])
        kind = cfg.get("kind") or "folder"
        if kind == "folder":
            parent, store = os.path.dirname(os.path.normpath(cfg["path"])), os.path.basename(os.path.normpath(cfg["path"]))
            cfg["path"] = parent
            cfg["vol"] = volume_of(parent, self._roots())
        elif kind == "s3":
            parts = str(cfg.get("prefix") or "").strip("/").split("/")
            store, cfg["prefix"] = parts[-1], "/".join(parts[:-1])
        else:
            raw = str(cfg.get("path") or "").replace("\\", "/")
            lead = "/" if raw.startswith("/") else ""
            parts = [p for p in raw.split("/") if p]
            store, cfg["path"] = parts[-1], lead + "/".join(parts[:-1])
        if any(x.get("store") == store and bd.describe(x["dest"]) == bd.describe(cfg) for x in self.jobs):
            raise RuntimeError("This backup is already in your list.")
        snaps = repo.snapshots()
        newest = repo.read_snapshot(snaps[0]["id"]) if snaps else {}
        sources, missing = [], []
        roots = self._roots()
        for s in newest.get("sources", []):
            if s.get("type") == "image":
                sources.append({k: s.get(k) for k in ("type", "disk", "serial", "model", "size", "label")} | {"partNumber": s.get("part")})
            else:
                p = s.get("path") or ""
                sources.append({"type": "path", "path": p, "vol": volume_of(p, roots) if os.path.exists(p) else None, "label": s.get("label") or _label_of(p)})
                if not os.path.exists(p):
                    missing.append(p)
        j = {"id": secrets.token_hex(5), "name": (name or newest.get("job") or store.replace("DiskWorks Backup - ", "")).strip()[:80],
             "created": time.time(), "store": store, "enabled": True, "sources": sources, "dest": {k: v for k, v in cfg.items() if k != "secret"},
             "excludes": list(br.DEFAULT_EXCLUDES), "schedule": {"freq": "hourly", "every": 1, "at": "12:00", "day": 0, "onConnect": True},
             "retention": dict(DEFAULT_POLICY), "encrypt": repo.encrypted, "verify": True, "notify": True, "thinWhenFull": True,
             "maxBytes": 0, "compression": "standard",
             **{k: v for k, v in (newest.get("settings") or {}).items() if v is not None},
             "secret": bd.protect(o.get("secret") or ""), "password": bd.protect(o.get("password") or ""),
             "state": {"versions": len(snaps), "lastSuccess": snaps[0]["ts"] if snaps else None, "newest": snaps[0]["ts"] if snaps else None,
                       "oldest": snaps[-1]["ts"] if snaps else None}}
        with self.lock:
            self.jobs.append(j)
            self._save()
        self._ev("info", f"Added from an existing backup at {bd.describe(o['cfg'])}", job=j["id"])
        return {"ok": True, "job": self.public(j), "missing": missing}

    # -- destinations / stores -----------------------------------------------------------------------
    def _roots(self) -> list[dict]:
        try:
            return volume_roots(self.app.current_inventory())
        except RuntimeError:
            return []

    def _dest_cfg(self, j: dict) -> dict:
        d = dict(j["dest"])
        if d.get("kind", "folder") == "folder":
            p = resolve_path(d["path"], d.get("vol"), self._roots())
            if p is None:
                lab = (d.get("vol") or {}).get("label")
                raise RuntimeError(f"The destination drive{' ' + lab if lab else ''} is not connected.")
            d["path"] = p
        return bd.sub(d, j["store"])

    def _open_job_store(self, j: dict, create: bool):
        dest = bd.open_dest(self._dest_cfg(j), bd.unprotect(j.get("secret", "")), self.app.sd)
        repo = br.Repo(dest, bd.unprotect(j.get("password", "")) or None, self.cache_dir)
        if repo.exists():
            repo.open()
        elif create:
            if j.get("state", {}).get("versions"):
                raise RuntimeError("The backup is missing at the destination (it had versions before). "
                                   "Check that the right drive / share is connected.")
            repo.create(bool(j.get("encrypt")))
        else:
            raise RuntimeError("No backup has been made to this destination yet.")
        return repo

    def test(self, b: dict) -> dict:
        cfg = dict(b.get("dest") or {})
        secret = str(b.get("secret") or "")
        if not secret and b.get("id"):
            try:
                secret = bd.unprotect(self.job(str(b["id"])).get("secret", ""))
            except RuntimeError:
                pass
        if cfg.get("kind", "folder") == "folder":
            p = str(cfg.get("path") or "")
            if not p:
                raise RuntimeError("Choose a folder.")
            if not os.path.isdir(p):
                raise RuntimeError(f"{p} does not exist (or the drive is not connected).")
        dest = bd.open_dest(cfg, secret, self.app.sd)
        try:
            r = dest.check()
            r["fingerprint"] = getattr(dest, "fingerprint", None)
            stores = [n for n in dest.listdirs() if n.startswith("DiskWorks Backup")]
            r["stores"] = stores
            r["isStore"] = dest.exists("config.json")
            return r
        finally:
            dest.close()

    def open_store(self, b: dict) -> dict:
        """Open a backup store that is not (or not any more) a job of this computer, for restore."""
        cfg = dict(b.get("dest") or {})
        secret = str(b.get("secret") or "")
        password = str(b.get("password") or "") or None
        dest = bd.open_dest(cfg, secret, self.app.sd)
        repo = br.Repo(dest, password, self.cache_dir)
        if not repo.exists():
            stores = [n for n in dest.listdirs() if dest.exists(n + "/config.json")] if hasattr(dest, "listdirs") else []
            dest.close()
            if len(stores) == 1:
                cfg = bd.sub(cfg, stores[0])
                return self.open_store({**b, "dest": cfg})
            if stores:
                return {"choose": stores}
            raise RuntimeError("There is no DiskWorks backup there.")
        repo.open()
        handle = f"open:{secrets.token_hex(4)}"
        self.opened[handle] = {"repo": repo, "label": bd.describe(cfg), "snaps": None, "info": {}, "cfg": cfg, "secret": secret, "password": password}
        return {"ok": True, "handle": handle, "label": bd.describe(cfg), "encrypted": repo.encrypted}

    def close_store(self, handle: str) -> dict:
        o = self.opened.pop(handle, None)
        if o:
            try:
                o["repo"].dest.close()
            except Exception:
                pass
        return {"ok": True}

    def _handle(self, handle: str) -> dict:
        o = self.opened.get(handle)
        if o:
            return o
        if handle.startswith("job:"):
            j = self.job(handle[4:])
            repo = self._open_job_store(j, create=False)
            o = {"repo": repo, "label": j["name"], "snaps": None, "info": {}, "job": j["id"]}
            self.opened[handle] = o
            return o
        raise RuntimeError("That backup is not open any more; open it again.")

    def versions(self, handle: str, refresh: bool) -> dict:
        o = self._handle(handle)
        repo = o["repo"]
        if refresh or o["snaps"] is None:
            o["snaps"] = repo.snapshots()
        need = [s["id"] for s in o["snaps"] if s["id"] not in o["info"]]
        if need:
            with cf.ThreadPoolExecutor(8 if repo.dest.remote else 2) as ex:
                for sid, info in zip(need, ex.map(lambda x: _safe(lambda: repo.read_info(x)), need)):
                    o["info"][sid] = info or {"id": sid}
        out = []
        for s in o["snaps"]:
            i = o["info"].get(s["id"]) or {}
            out.append({"id": s["id"], "ts": s["ts"], "pinned": s["pinned"], "stats": i.get("stats"), "sources": i.get("sources"),
                        "host": i.get("host"), "job": i.get("job")})
        if o.get("job"):
            with self.lock:
                try:
                    j = self.job(o["job"])
                    j.setdefault("state", {})["versions"] = len(out)
                    self._save()
                except RuntimeError:
                    pass
        return {"versions": out, "label": o["label"], "encrypted": repo.encrypted}

    def _snapshot(self, handle: str, sid: str) -> dict:
        key = (handle, sid)
        snap = self.snap_cache.get(key)
        if snap is None:
            snap = self._handle(handle)["repo"].read_snapshot(sid)
            tree: dict[tuple, list] = {}
            for e in snap.get("entries", []):
                src, rel = e[0], e[1]
                parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
                tree.setdefault((src, parent), []).append(e)
            snap["_tree"] = tree
            if len(self.snap_cache) > 3:
                self.snap_cache.pop(next(iter(self.snap_cache)))
            self.snap_cache[key] = snap
        return snap

    def browse(self, handle: str, sid: str, src: int, path: str) -> dict:
        snap = self._snapshot(handle, sid)
        if src < 0:
            return {"sources": [{"index": i, **{k: s.get(k) for k in ("type", "path", "label", "size", "part", "model")}} for i, s in enumerate(snap["sources"])]}
        tree = snap["_tree"]
        items = []
        for e in tree.get((src, path), []):
            name = e[1].rsplit("/", 1)[-1]
            size = e[3]
            count = 1
            if e[2] == "d":
                size, count = _dir_total(tree, src, e[1])
            items.append({"name": name, "path": e[1], "type": e[2], "size": size, "mtime": e[4] / 1e9 if e[4] else None, "count": count})
        items.sort(key=lambda x: (x["type"] != "d", x["name"].lower()))
        return {"items": items, "source": {k: snap["sources"][src].get(k) for k in ("type", "path", "label", "size", "part", "model")}}

    # -- snapshots: the one-time approval (0.9.5, dw_snap.py) ---------------------------------------------
    def snap_state(self) -> dict:
        import dw_snap
        kind = "vss" if IS_WIN else "lvm" if sys.platform.startswith("linux") else None
        return {"supported": dw_snap.supported(), "installed": dw_snap.installed(), "kind": kind}

    def _elevated(self, wait: float = 120):
        """The helper, started (one prompt) when it is not running yet."""
        app = self.app
        if not app.helper_ready():
            app.start_helper()
            t0 = time.time()
            while time.time() - t0 < wait and not app.helper_ready():
                if app.helper is not None and app.helper.state == "failed":
                    break
                time.sleep(0.3)
        if not app.helper_ready():
            raise RuntimeError("Administrator approval is needed once for this; it was not given.")
        return app.helper

    def snap_install(self) -> dict:
        import dw_snap
        if IS_WIN:
            import dw_vss
            user = f"{os.environ.get('USERDOMAIN') or ''}\\{os.environ.get('USERNAME') or ''}".strip("\\")
            self._elevated().request("vss_install", {"stateDir": self.app.sd, "user": user}, timeout=180)
            dw_vss.forget_cache()
            r = dw_vss.request(self.app.sd, "ping", timeout=60)       # it must really run elevated, started by us
            if not r.get("admin"):
                raise RuntimeError("The snapshot task runs, but without administrator rights: this account is not an administrator itself.")
        elif sys.platform.startswith("linux"):
            import dw_lvm
            import getpass
            self._elevated().request("lvm_install", {"user": getpass.getuser()}, timeout=120)
            dw_lvm.forget_cache()
            if not dw_lvm.request("ping", timeout=30).get("root"):
                raise RuntimeError("The snapshot tool was installed but does not run as root.")
        else:
            raise RuntimeError("Snapshots are available on Windows (VSS) and on Linux with LVM. Here backups are plain copies.")
        self.app.info("Backup: snapshots are approved on this computer (the snapshot tool is installed)")
        return {"ok": True, **self.snap_state()}

    def snap_remove(self) -> dict:
        with self.lock:
            using = [j["name"] for j in self.jobs if j.get("snapshot")]
        if using:
            raise RuntimeError("Still used by: " + ", ".join(using[:4]) + ". Untick the option in those backups first.")
        self._elevated().request("vss_remove" if IS_WIN else "lvm_remove", {}, timeout=180)
        if IS_WIN:
            import dw_vss
            dw_vss.forget_cache()
        else:
            import dw_lvm
            dw_lvm.forget_cache()
        self.app.info("Backup: the snapshot tool was removed")
        return {"ok": True, **self.snap_state()}

    def snap_method(self, paths: list[str]) -> dict:
        """What a backup of these folders would use, and why, before it starts."""
        import dw_snap
        out, seen = [], {}
        roots = self._roots()
        for p in paths:
            rp = resolve_path(p, None, roots) or p
            vol = dw_snap.volume_of(rp) if dw_snap.supported() else None
            key = vol or rp
            if key not in seen:
                seen[key] = dw_snap.method(rp) if dw_snap.supported() else ("plain", "this system has no snapshots DiskWorks can use")
            m, why = seen[key]
            out.append({"path": p, "volume": (vol[:2] if IS_WIN and vol else vol) or p, "method": m, "name": dw_snap.NAMES[m], "why": why})
        return {"methods": out}

    # -- a stored drive image straight onto a drive (0.9.4) --------------------------------------------
    def restore_disk(self, b: dict, port: int) -> dict:
        """Write a backed-up drive image onto a drive (or a partition image into a partition) without
        an .img file in between: the disk writer (elevated helper) pulls the image from this app over
        its own loopback port, one stored piece at a time, and verifies what it wrote."""
        import secrets
        handle, sid, si = str(b.get("handle")), str(b.get("sid")), int(b.get("src") or 0)
        if self.running() or self.queue:
            raise RuntimeError("A backup task is running; wait for it to finish (or skip it), then restore the drive.")
        if getattr(self, "disk_stream", None):
            raise RuntimeError("A drive is already being restored.")
        o = self._handle(handle)
        snap = self._snapshot(handle, sid)
        if not 0 <= si < len(snap["sources"]) or snap["sources"][si].get("type") != "image":
            raise RuntimeError("That is not a drive image.")
        src = snap["sources"][si]
        e = next((x for x in snap["entries"] if x[0] == si and x[2] == "i"), None)
        if e is None:
            raise RuntimeError("That version does not hold the drive image.")
        if src.get("part") and not b.get("part"):
            raise RuntimeError("This is the image of one partition; choose the partition to restore it into.")
        if not src.get("part") and b.get("part"):
            raise RuntimeError("This is the image of a whole drive; choose a drive, not a partition.")
        token = secrets.token_hex(24)
        st = {"token": token, "repo": o["repo"], "entry": e, "error": None, "served": False, "label": src.get("label") or "drive"}
        self.disk_stream = st

        def on_end(why):
            self.disk_stream = None
            with self.qcv:
                self.qcv.notify_all()
            if why is None:
                return None
            return f"{why} ({st['error']})" if st["error"] else why

        body = {"disk": b.get("disk"), "confirm": bool(b.get("confirm")), "verify": True}
        if b.get("part"):
            body["part"] = b["part"]
        try:
            return self.app.jobs.image.start("image_write", body, "Restoring a drive image",
                                             stream={"url": f"http://127.0.0.1:{port}/api/backup/imagestream?t={token}",
                                                     "size": int(e[3]), "name": f"{st['label']} ({_when(snap['ts'])})"}, on_end=on_end)
        except Exception:
            self.disk_stream = None
            raise

    def _serve_image(self, h, token: str) -> None:
        import hmac
        st = getattr(self, "disk_stream", None)
        if not st or st["served"] or not hmac.compare_digest(st["token"], token):
            h.send_error(404)
            return
        st["served"] = True                     # one reader, once
        e, repo = st["entry"], st["repo"]
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Content-Length", str(int(e[3])))
        h.end_headers()
        left = int(e[3])
        zero_ids: set[str] = set()
        zeros = bytes(br.CHUNK)
        try:
            for cid in e[6] or []:
                if self.disk_stream is not st or left <= 0:
                    break
                if cid in zero_ids:
                    data = zeros
                else:
                    data = repo.get_chunk(cid)
                    if len(data) == br.CHUNK and not data.strip(b"\0"):
                        zero_ids.add(cid)
                data = data[:left]
                h.wfile.write(data)
                left -= len(data)
        except (BrokenPipeError, ConnectionError):
            pass                                # the writer stopped (cancelled or failed); it reports why
        except Exception as ex:                 # the backup could not be read: the writer sees a short stream
            st["error"] = f"the backup could not be read: {ex}"
            self.app.info(f"Backup: restoring {st['label']} to a drive stopped: {ex}")
        h.close_connection = True

    def pin(self, handle: str, sid: str, on: bool) -> dict:
        o = self._handle(handle)
        o["repo"].pin(sid, on)
        for s in o["snaps"] or []:
            if s["id"] == sid:
                s["pinned"] = on
        return {"ok": True}

    def pick(self, what: str) -> dict:
        if not self.app.windows:
            return {"path": None, "browser": True}
        import webview
        win = self.app.windows[0]
        kind = {"folder": webview.FileDialog.FOLDER, "file": webview.FileDialog.OPEN}.get(what, webview.FileDialog.FOLDER)
        res = win.create_file_dialog(kind, allow_multiple=(what == "file"))
        if not res:
            return {"path": None}
        paths = list(res) if isinstance(res, (list, tuple)) else [res]
        return {"path": paths[0], "paths": paths}

    # -- queue ---------------------------------------------------------------------------------------
    def enqueue(self, task: dict) -> dict:
        with self.qcv:
            if task["kind"] == "backup":
                self.job(task["job"])
                if any(t.get("job") == task["job"] and t["kind"] == "backup" for t in self.queue) or \
                        (self.state.get("running") and self.state.get("job") == task["job"] and self.state.get("kind") == "backup"):
                    return {"ok": True, "already": True}
            if task["kind"] == "restore" and not task.get("items"):
                raise RuntimeError("Choose what to restore.")
            task["queuedAt"] = time.time()
            self.queue.append(task)
            self.qcv.notify_all()
        return {"ok": True, "queued": len(self.queue)}

    def cancel(self) -> dict:
        self.cancel_flag.set()          # the running task only; queued ones still run
        return {"ok": True}

    def running(self) -> bool:
        return bool(self.state.get("running"))

    def _task_text(self, t: dict) -> dict:
        name = ""
        if t.get("job"):
            try:
                name = self.job(t["job"])["name"]
            except RuntimeError:
                pass
        return {"kind": t["kind"], "job": t.get("job"), "name": name, "why": t.get("why")}

    def _worker(self) -> None:
        try:        # snapshots a crash or power cut left behind: none is in use before the first task
            import dw_snap
            if dw_snap.installed():
                n = dw_snap.sweep(self.app.sd)
                if n:
                    self.app.info(f"Backup: removed {n} snapshot{'' if n == 1 else 's'} left over from an interrupted backup")
        except Exception as e:
            self.app.info(f"Backup: left-over snapshots could not be checked ({e})")
        while not self.app.stop.is_set():
            with self.qcv:
                while (not self.queue or getattr(self, "disk_stream", None)) and not self.app.stop.is_set():
                    self.qcv.wait(2)
                if self.app.stop.is_set():
                    return
                task = self.queue.pop(0)
            self.cancel_flag.clear()
            try:
                getattr(self, "_t_" + task["kind"])(task)
            except Exception as e:     # the task records its own errors; this is a last resort
                self._ev("error", f"{type(e).__name__}: {e}")
            finally:
                self.state = {**self.state, "running": False, "finished": time.time()}

    def _ev(self, kind: str, msg: str, job=None, **kw) -> None:
        """An event for the page (toasts) and, when it belongs to a backup, that backup's own log
        (the last 60 entries, kept in its state; shown under the card's Details)."""
        # job=False: about no backup, even while one runs
        jid = None if job is False else (job or (self.state.get("job") if self.state.get("running") else None))
        ev = {"type": kind, "msg": msg, "t": time.time(), "job": jid, **kw}
        self.events.push(ev)
        if not jid:
            self.app.info(f"Backup: {msg}")       # not about one backup (e.g. Open a backup): the Log tab
        if jid:
            with self.lock:
                j = next((x for x in self.jobs if x["id"] == jid), None)
                if j is not None:
                    log = j.setdefault("state", {}).setdefault("log", [])
                    log.append({"t": ev["t"], "type": kind, "msg": msg})
                    del log[:-60]

    def _progress(self, **kw) -> None:
        self.state.update(kw)

    def _cancelled(self) -> bool:
        return self.cancel_flag.is_set() or self.app.stop.is_set()

    # -- scheduler -------------------------------------------------------------------------------------
    def _scheduler(self) -> None:
        time.sleep(20)          # let the inventory settle after start
        while not self.app.stop.is_set():
            try:
                self._tick()
            except Exception as e:
                self._ev("error", f"the schedule check failed: {e}", job=False)
            self.app.stop.wait(20)

    def _fresh_drives(self, force: bool = False) -> None:
        """Re-read the drive list when drives were attached / removed since the last look (or when forced)."""
        sig = mount_signature()
        if force or sig != getattr(self, "_mount_sig", None):
            self._mount_sig = sig
            try:
                self.app.refresh_inventory()
            except Exception:
                pass

    def _tick(self) -> None:
        self._fresh_drives()
        now = time.time()
        roots = self._roots()
        for j in list(self.jobs):
            if not j.get("enabled", True):
                continue
            d = j["dest"]
            if d.get("kind", "folder") == "folder":
                avail = resolve_path(d["path"], d.get("vol"), roots) is not None
            else:
                avail = True
            was = self.avail.get(j["id"])
            self.avail[j["id"]] = avail
            busy = any(t.get("job") == j["id"] for t in self.queue) or (self.state.get("running") and self.state.get("job") == j["id"])
            if busy or not avail:
                continue
            due = next_due(j, now)
            st = j.get("state") or {}
            if due is not None and due <= now:
                self.enqueue({"kind": "backup", "job": j["id"], "why": "schedule"})
            elif (j.get("schedule") or {}).get("onConnect") and was is False and \
                    now - max(float(st.get("lastSuccess") or 0), float(st.get("lastCancel") or 0)) > CONNECT_GAP:
                self._ev("info", f"{j['name']}: the destination drive was connected", job=j["id"])
                self.enqueue({"kind": "backup", "job": j["id"], "why": "connected"})

    # -- backup ------------------------------------------------------------------------------------------
    def _t_backup(self, task: dict) -> None:
        j = self.job(task["job"])
        t0 = time.time()
        self.events.clear()
        self.state = {"running": True, "kind": "backup", "job": j["id"], "name": j["name"], "phase": "Connecting", "started": t0,
                      "files": 0, "filesTotal": 0, "bytes": 0, "bytesTotal": 0, "uploaded": 0, "current": "", "why": task.get("why")}
        self._ev("info", f"{j['name']}: backup started ({ {'now': 'on request', 'schedule': 'scheduled', 'connected': 'drive connected'}.get(task.get('why'), task.get('why')) })")
        st = j.setdefault("state", {})
        st["lastRun"] = t0
        if (j["dest"].get("kind") or "folder") == "folder" or any(s.get("type") == "image" or s.get("vol") for s in j["sources"]):
            self._fresh_drives(force=True)          # where the drives are now, not when a window last looked
        repo = None
        result: dict = {}
        try:
            repo = self._open_job_store(j, create=True)
            repo.lock("backing up")
            repo.level = COMPRESSION.get(j.get("compression") or "standard", 3)
            self._progress(phase="Reading what the backup already holds")
            repo.load_known()
            runner = Runner(self, j, repo)
            try:
                result = runner.run()
            except BaseException:
                try:                                  # whatever stopped it, keep what is stored for the next run
                    runner.pool.shutdown(wait=True)
                    runner._save_checkpoint()
                except Exception:
                    pass
                raise
            finally:
                runner.release()
            if self._cancelled():
                raise _Cancelled()
            self._progress(phase="Thinning old versions")
            pruned = self._prune(repo, j.get("retention") or DEFAULT_POLICY)
            result["pruned"] = pruned
            if j.get("maxBytes"):
                self._make_room(repo, 0, j, after=True)
            # the backup's size: a running total; measured in full (a listing of everything stored, slow on
            # cloud / SFTP / SMB) only on a local drive, after versions were removed, or once a day
            fresh = time.time() - float(st.get("measuredAt") or 0) < 86400 and st.get("storeBytes") is not None
            if repo.dest.remote and fresh and not pruned:
                st["storeBytes"] = int(st["storeBytes"]) + int(result.get("uploaded") or 0)
            else:
                self._progress(phase="Measuring the backup")
                self._store_bytes(repo, j, fresh=True)
            snaps = repo.snapshots()
            first = not st.get("lastSuccess")                       # this backup's first finished run
            had_skips = bool((st.get("lastResult") or {}).get("skippedCount"))
            st.update({"lastSuccess": t0, "lastError": None, "lastCancel": None, "alerted": False, "lastResult": result, "versions": len(snaps),
                       "newest": snaps[0]["ts"] if snaps else None, "oldest": snaps[-1]["ts"] if snaps else None})
            sp = repo.dest.space()
            if sp:
                st["destSpace"] = sp
            what = ", ".join(x for x in ((f"{result['files']:,} file" + ("" if result["files"] == 1 else "s")) if result["files"] or not result.get("images") else "",
                                         (f"{result['images']} drive image" + ("" if result["images"] == 1 else "s")) if result.get("images") else "") if x)
            msg = (f"{j['name']}: backed up {what} ({_size(result['bytes'])}); "
                   f"{_size(result['uploaded'])} new data stored" + (f"; {pruned} old version(s) removed" if pruned else "")
                   + (f"; {result['skippedCount']} item(s) could not be read" if result.get("skippedCount") else ""))
            self._ev("done", msg)
            # 0.9.9: a finished backup is the normal case and says nothing. Notified: the first backup (it can
            # take hours; this is when the files are safe for the first time), and files that could not be
            # read when the run before had none (the same ones every hour are not news).
            if j.get("notify", True):
                if first:
                    self._notify("First backup finished. " + msg)
                elif result.get("skippedCount") and not had_skips:
                    self._notify(msg)
        except _Cancelled:
            st["lastError"] = None
            st["lastCancel"] = time.time()
            self._ev("warn", f"{j['name']}: backup skipped. The next scheduled backup continues where this one stopped.")
        except Exception as e:
            st["lastError"] = str(e)
            self._ev("error", f"{j['name']}: backup failed: {e}")
            if j.get("notify", True) and not st.get("alerted"):   # once per backup until it works again (it is retried every 15 minutes)
                st["alerted"] = True
                self._notify(f"Backup '{j['name']}' failed: {e}")
                self._alert(j["name"], str(e))
        finally:
            if repo:
                repo.unlock()
                repo.save_known()
                try:
                    repo.dest.close()
                except Exception:
                    pass
            st["lastDuration"] = time.time() - t0
            self.opened.pop("job:" + j["id"], None)
            with self.lock:
                self._save()

    def _prune(self, repo, policy: dict) -> int:
        snaps = repo.snapshots()
        _keep, drop = br.retention_plan(snaps, policy)
        for sid in drop:
            repo.delete_snapshot(sid)
            self._ev("info", f"Removed the version from {_when(br._sid_time(sid))} (thinning)")
        if drop:
            self._progress(phase="Removing data no version uses")
            r = repo.gc(progress=lambda m: self._progress(current=m), cancel=self._cancelled)
            self._ev("info", f"Freed {r.get('removed', 0):,} unused chunks")
        return len(drop)

    def _make_room(self, repo, need: int, job: dict, after: bool = False) -> None:
        """Remove the oldest versions (never locked ones, never the newest) while
          - the destination's free space is below what this backup may add (`thinWhenFull`, the
            default; only where the destination reports its space), or
          - this backup would take more than the job's limit (`maxBytes`).
        `need` is the changed data before compression and de-duplication, so before a backup this
        errs on the side of room; after it (`after`, need 0) the measured size is enforced exactly."""
        cap = int(job.get("maxBytes") or 0)
        full = bool(job.get("thinWhenFull", True)) and not after
        if not cap and not full:
            return
        want = (int(need * 1.05) + 256 * 2**20) if need or not after else 0

        def short(fresh: bool = False) -> tuple[int, str]:
            gaps = []
            if full:
                sp = repo.dest.space()
                if sp and sp.get("total"):
                    gaps.append((want - sp["free"], f"the destination has {_size(sp['free'])} free"))
            if cap:
                used = self._store_bytes(repo, job, fresh)
                gaps.append((used + want - cap, f"this backup uses {_size(used)} of its {_size(cap)} limit"))
            return max(gaps, default=(0, ""))

        lack, why = short()
        if lack <= 0:
            return
        snaps = repo.snapshots()
        candidates = [x for x in reversed(snaps[1:]) if not x.get("pinned")]
        for x in candidates:
            if self._cancelled():
                return
            repo.delete_snapshot(x["id"])
            self._progress(phase="Making room: removing the oldest versions", current=_when(x["ts"]))
            repo.gc(cancel=self._cancelled)
            self._ev("warn", f"Removed the version from {_when(x['ts'])} to make room ({why})")
            lack, why = short(fresh=True)
            if lack <= 0:
                return
        if after:
            self._ev("warn", f"This backup is over its limit ({why}) and has no older unlocked versions left to remove.")
        else:
            self._ev("warn", f"Not much room: {why}, and up to {_size(need)} may be new"
                             + (" (no older unlocked versions left to remove)" if snaps[1:] else "")
                             + ". The backup continues and stops if the space runs out.")

    def _store_bytes(self, repo, job: dict, fresh: bool = False) -> int:
        """What this backup takes at the destination; the remembered figure when it is under a day old."""
        st = job.setdefault("state", {})
        if not fresh and st.get("storeBytes") is not None and time.time() - float(st.get("measuredAt") or 0) < 86400:
            return int(st["storeBytes"])
        try:
            st["storeBytes"] = repo.usage()
            st["measuredAt"] = time.time()
        except Exception as e:
            self._ev("warn", f"Could not measure the backup's size: {e}")
        return int(st.get("storeBytes") or 0)

    def _alert(self, name: str, err: str) -> None:
        try:
            import dw_alert
            dw_alert.alert(f"DiskWorks: backup “{name}” failed", f"{err}\n\nDiskWorks tries again at the next scheduled time.",
                           on_open=self.app.show_windows)
        except Exception:
            pass

    # -- tray tooltip: the next backup (0.8.4) -------------------------------------------------
    def tooltip_text(self, now: float | None = None) -> str:
        now = now or time.time()
        st = self.state
        if st.get("running"):
            pct = ""
            if st.get("bytesTotal"):
                pct = f" {min(100, int(100 * (st.get('bytes') or 0) / st['bytesTotal']))}%"
            verb = {"backup": "Backing up", "restore": "Restoring", "check": "Checking"}.get(st.get("kind"), "Working on")
            return f"{verb} {st.get('name') or ''}{pct}".strip()
        best = None
        failed = []
        for j in self.jobs:
            if not j.get("enabled", True):
                continue
            s = j.get("state") or {}
            if s.get("lastError") and (s.get("lastRun") or 0) > (s.get("lastSuccess") or 0):
                failed.append(j["name"])
            due = next_due(j, now)
            if due is not None and (best is None or due < best[0]):
                best = (due, j)
        lines = []
        if best:
            due, j = best
            if self.avail.get(j["id"]) is False:
                lines.append(f"Next backup: {j['name']} when its drive is connected")
            elif due <= now + 1:
                lines.append(f"Next backup: {j['name']} now")
            else:
                lines.append(f"Next backup: {j['name']} in {_dur(due - now)}")
        elif self.jobs:
            lines.append("No backup scheduled")
        if failed:
            lines.append(f"Last backup failed: {', '.join(failed)}")
        return "\n".join(lines)

    def _tooltip_loop(self) -> None:
        import diskworks
        last = None
        while not self.app.stop.is_set():
            t = getattr(self.app, "tray", None)
            if t is not None:
                try:
                    text = self.tooltip_text()
                    title = f"DiskWorks {diskworks.VERSION}" + (f"\n{text}" if text else "")
                    if title != last:
                        t.set_title(title)
                        last = title
                except Exception:
                    pass
            soon = self._next_due_in()
            self.app.stop.wait(1 if soon is not None and soon < 185 else 5 if self.state.get("running") else 20)

    def _next_due_in(self) -> float | None:
        """Seconds to the next scheduled backup (for the tooltip's per-second countdown)."""
        now = time.time()
        dues = [next_due(j, now) for j in self.jobs if j.get("enabled", True) and self.avail.get(j["id"]) is not False]
        dues = [d for d in dues if d is not None]
        return min(dues) - now if dues else None

    def _notify(self, msg: str) -> None:
        t = getattr(self.app, "tray", None)
        if t:
            try:
                t.notify(msg)
            except Exception:
                pass

    # -- other tasks ----------------------------------------------------------------------------------
    def _begin(self, kind: str, label: str, task: dict) -> dict:
        self.events.clear()
        h = task.get("handle") or ""
        self.state = {"running": True, "kind": kind, "job": h[4:] if h.startswith("job:") else None,
                      "name": label, "phase": "Starting", "started": time.time(), "files": 0, "filesTotal": 0, "bytes": 0, "bytesTotal": 0,
                      "uploaded": 0, "current": ""}
        return self._handle(task["handle"])

    def _t_restore(self, task: dict) -> None:
        try:
            o = self._begin("restore", "Restore", task)
            n = Restorer(self, o["repo"], self._snapshot(task["handle"], task["sid"]), task).run()
            self._ev("done", f"Restored {n['files']:,} file{'' if n['files'] == 1 else 's'} ({_size(n['bytes'])})" + (f"; {n['skipped']} skipped" if n.get("skipped") else "")
                     + (f"; {n['errors']} could not be written" if n.get("errors") else "") + f" to {n['where']}")
        except _Cancelled:
            self._ev("error", "Restore cancelled.")
        except Exception as e:
            self._ev("error", f"Restore failed: {e}")

    def _t_forget(self, task: dict) -> None:
        try:
            o = self._begin("forget", "Delete versions", task)
            repo = o["repo"]
            repo.lock("deleting versions")
            try:
                for sid in task["sids"]:
                    repo.delete_snapshot(sid)
                    self.snap_cache.pop((task["handle"], sid), None)
                    self._ev("info", f"Deleted the version from {_when(br._sid_time(sid))}")
                self._progress(phase="Removing data no version uses")
                r = repo.gc(progress=lambda m: self._progress(current=m), cancel=self._cancelled)
                self._ev("done", f"Deleted {len(task['sids'])} version(s); freed {r.get('removed', 0):,} chunks")
            finally:
                repo.unlock()
            o["snaps"] = None
        except Exception as e:
            self._ev("error", f"Could not delete: {e}")

    def _t_check(self, task: dict) -> None:
        try:
            o = self._begin("check", "Check backup", task)
            repo = o["repo"]
            self._progress(phase="Listing stored data")
            present = {r.rsplit("/", 1)[-1] for r in repo.dest.walk("objects")}
            snaps = repo.snapshots()
            need: set[str] = set()
            missing_by = {}
            for i, s in enumerate(snaps):
                self._progress(phase=f"Reading version {i + 1} of {len(snaps)}")
                snap = repo.read_snapshot(s["id"])
                ids = {c for e in snap.get("entries", []) if len(e) > 6 and e[6] for c in e[6]}
                miss = ids - present
                if miss:
                    missing_by[s["id"]] = len(miss)
                need |= ids
            bad = 0
            if task.get("full"):
                todo = sorted(need & present)
                self._progress(phase="Reading back every chunk", filesTotal=len(todo))
                with cf.ThreadPoolExecutor(6 if repo.dest.remote else 2) as ex:
                    for k, ok in enumerate(ex.map(lambda c: _safe(lambda: repo.get_chunk(c) and True), todo)):
                        if self._cancelled():
                            raise _Cancelled()
                        if not ok:
                            bad += 1
                        self._progress(files=k + 1)
            if missing_by or bad:
                self._ev("error", f"Problems found: {sum(missing_by.values())} missing chunk(s) in {len(missing_by)} version(s)"
                         + (f", {bad} damaged chunk(s)" if bad else "") + ". Run a backup to store the current files again.")
                if repo.cache_dir:
                    repo.load_known(force_list=True)
            else:
                self._ev("done", f"Backup is healthy: {len(snaps)} version(s), {len(need):,} chunks" + (" all read back and verified" if task.get("full") else " present"))
        except _Cancelled:
            self._ev("error", "Check cancelled.")
        except Exception as e:
            self._ev("error", f"Check failed: {e}")


class _Cancelled(Exception):
    pass


# -- one backup run ----------------------------------------------------------------------------------------
class Runner:
    def __init__(self, svc: Backup, job: dict, repo):
        self.svc, self.job, self.repo = svc, job, repo
        self.exclude = br.Excluder(job.get("excludes") or [])
        self.snaps: dict[str, dict | None] = {}      # volume ("C:\\", "/home") -> its snapshot for this run (None: plain copy)
        self.methods: dict[str, tuple[str, str]] = {}   # volume -> (method, why plain)
        self.mounts: set[str] = set()                # Linux: other file systems mounted inside a snapshotted one
        self.changed: list[str] = []                 # plain copy: files that kept changing while they were read
        self.changed_count = 0
        self.retry_budget = 40                       # plain copy: locked files worth waiting for
        self.last_snap_check = time.time()
        self.skipped: list[str] = []
        self.skipped_count = 0
        self.stats = {"files": 0, "images": 0, "dirs": 0, "bytes": 0, "read": 0, "uploaded": 0, "newChunks": 0, "reused": 0}
        self.lock = threading.Lock()
        workers = 6 if repo.dest.remote else 3
        self.pool = cf.ThreadPoolExecutor(workers)
        self.slots = threading.BoundedSemaphore(workers * 2)
        self.futures: list = []
        self.error: Exception | None = None
        # resume: files completely stored by a skipped / failed / interrupted run of this backup
        self.cp_path = os.path.join(svc.cache_dir, f"{repo.rid}-{job['id']}.partial.json")
        self.cp_entries: dict[str, list] = {}       # "base\0rel" -> [size, mtime_ns, mode, chunks]
        self.cp_keys: set = set()
        self.base_bytes = 0
        self.last_cp = time.time()
        self.last_touch = time.time()
        dcfg = job["dest"]
        self.skip_dir = None
        if dcfg.get("kind", "folder") == "folder":
            try:
                self.skip_dir = _norm(svc._dest_cfg(job)["path"])
            except RuntimeError:
                pass

    # -- snapshots: read a frozen copy of the volume (dw_snap.py: Windows VSS, Linux LVM) ----------------
    def _frozen(self, p: str) -> str:
        """Where to read p from: a snapshot of its volume when the backup asks for one and one can be made."""
        if not self.job.get("snapshot"):
            return p
        import dw_snap
        if not dw_snap.supported():
            return p
        vol = dw_snap.volume_of(p)
        if vol is None:
            self.methods.setdefault(p, ("plain", "it is a network path"))
            return p
        if vol not in self.snaps:
            self.snaps[vol] = None
            name = vol[:2] if IS_WIN else vol
            try:
                self.svc._progress(phase=f"Taking a snapshot of {name}")
                s = dw_snap.create(self.svc.app.sd, p)
                self.snaps[vol] = s
                self.methods[vol] = (s["kind"], "")
                self.svc._ev("info", f"Method for {name}: {dw_snap.NAMES[s['kind']]} (files are read as they were at this moment; open files are included)")
                if s.get("warn"):
                    self.svc._ev("warn", f"{name}: {s['warn']}")
                if not IS_WIN:
                    self.mounts = _mountpoints()
            except Exception as e:
                self.methods[vol] = ("plain", str(e))
                self.svc._ev("warn", f"Method for {name}: {dw_snap.NAMES['plain']}, because {e}")
        s = self.snaps[vol]
        return dw_snap.frozen_path(s, os.path.realpath(p) if not IS_WIN else p) if s else p

    def _is_frozen(self, path: str) -> bool:
        return any(s and path.startswith(s["frozen"]) for s in self.snaps.values())

    def _live(self, path: str) -> str:
        if not self.snaps:
            return path
        import dw_snap
        return dw_snap.live_path(self.snaps.values(), path)

    def check_snaps(self) -> None:
        """A snapshot the system dropped (out of room) cannot be trusted: stop, save nothing."""
        import dw_snap
        for vol, s in self.snaps.items():
            if s:
                ok, why = dw_snap.still_good(self.svc.app.sd, s)
                if not ok:
                    raise RuntimeError(f"The snapshot of {vol[:2] if IS_WIN else vol} did not last for the whole backup: {why}. "
                                       "Nothing was saved from this run; the next one starts with a fresh snapshot.")

    def release(self) -> None:
        """Delete this run's snapshots (always, however the run ended)."""
        import dw_snap
        for vol, s in list(self.snaps.items()):
            if s:
                try:
                    dw_snap.delete(self.svc.app.sd, s)
                except Exception as e:
                    self.svc.app.info(f"Backup: the snapshot of {vol} could not be removed now ({e}); it is removed when DiskWorks next starts")
        self.snaps = {}

    def method_summary(self) -> tuple[str, str]:
        kinds = {m for m, _ in self.methods.values()}
        if not self.job.get("snapshot") or not kinds:
            return "plain", ""
        if kinds == {"plain"}:
            return "plain", next(w for _, w in self.methods.values())
        if len(kinds) == 1:
            return kinds.pop(), ""
        return "mixed", "; ".join(f"{v}: {w}" for v, (m, w) in self.methods.items() if m == "plain")

    def skip(self, path: str, why: str) -> None:
        path = self._live(path)
        self.skipped_count += 1
        if len(self.skipped) < 200:
            self.skipped.append(f"{path}: {why}")
        if self.skipped_count <= 20:
            self.svc._ev("warn", f"Skipped {path}: {why}")

    def run(self) -> dict:
        t0 = time.time()
        prev = self._previous()
        sources, roots = [], self.svc._roots()
        # 1. what to back up
        plan: list[tuple] = []         # (src_index, rel, kind, abs, stat-ish)
        self.svc._progress(phase="Looking at the files")
        for s in self.job["sources"]:
            if s["type"] == "path":
                p = resolve_path(s["path"], s.get("vol"), roots)
                if p is None:
                    raise RuntimeError(f"{s.get('label') or s['path']} is not available (is its drive connected?).")
                base = p if os.path.isdir(p) else os.path.dirname(p)
                sources.append({"type": "path", "path": p, "base": base, "label": s.get("label") or _label_of(p), "dir": os.path.isdir(p)})
                si = len(sources) - 1
                fp = self._frozen(p)
                if os.path.isdir(p):
                    self._scan(si, fp, "", plan, p)
                else:
                    try:
                        stt = os.stat(fp)
                        plan.append((si, os.path.basename(p), "f", fp, stt))
                    except OSError as e:
                        self.skip(p, _oserr(e))
            elif s["type"] == "image":
                disk, part = self._find_disk(s)
                size = int(part["size"] if part else disk["size"])
                sources.append({"type": "image", "label": s.get("label") or disk["name"], "size": size, "disk": disk["id"],
                                "model": disk.get("model"), "serial": disk.get("serial"),
                                "part": part["number"] if part else None, "start": int(part["start"]) if part else 0})
                plan.append((len(sources) - 1, _safe_name(sources[-1]["label"]) + ".img", "i", None, size))
        if self.svc._cancelled():
            raise _Cancelled()
        # 2. totals: what must be read (changed files, all images)
        reuse = {}
        todo_bytes = 0
        resumed, resumed_bytes = 0, 0
        for item in plan:
            si, rel, kind, ab, stt = item
            if kind == "f":
                key = (_norm(sources[si]["base"]), rel)
                pe = prev.get(key)
                if pe and pe[3] == stt.st_size and pe[4] == stt.st_mtime_ns and pe[6] is not None:
                    reuse[(si, rel)] = pe[6]
                    if key in self.cp_keys:
                        resumed += 1
                        resumed_bytes += stt.st_size
                else:
                    todo_bytes += stt.st_size
            elif kind == "i":
                todo_bytes += stt
        files_total = sum(1 for p in plan if p[2] in ("f", "i"))
        self.svc._make_room(self.repo, todo_bytes, self.job)
        # a continued backup keeps its percentage: what the skipped run stored counts as done
        self.base_bytes = resumed_bytes
        self.svc._progress(phase="Backing up", filesTotal=files_total, bytesTotal=todo_bytes + resumed_bytes, files=0,
                           bytes=resumed_bytes, bytesBase=resumed_bytes)
        if resumed:
            self.svc._ev("info", f"Continuing where the last backup stopped: {resumed:,} files ({_size(resumed_bytes)}) were already stored")
        self.svc._ev("info", f"{files_total:,} files, {_size(todo_bytes)} new or changed to read")
        entries = []
        done_files = 0
        for si, rel, kind, ab, stt in plan:
            if self.svc._cancelled():
                break
            if self.error:
                break
            if kind == "d":
                entries.append([si, rel, "d", 0, stt.st_mtime_ns, stt.st_mode & 0o7777, None])
                self.stats["dirs"] += 1
                continue
            if kind == "l":
                entries.append([si, rel, "l", 0, stt.st_mtime_ns, 0, None, stt.target])
                continue
            done_files += 1
            if kind == "f":
                chunks = reuse.get((si, rel))
                if chunks is not None:
                    self.stats["reused"] += 1
                else:
                    self.svc._progress(current=self._live(ab))
                    got = self._file(ab, stt)
                    if got is None:
                        continue
                    chunks, stt = got
                entries.append([si, rel, "f", stt.st_size, stt.st_mtime_ns, stt.st_mode & 0o7777, chunks])
                if stt.st_mtime_ns:
                    self.cp_entries[_norm(sources[si]["base"]) + "\0" + rel] = [stt.st_size, stt.st_mtime_ns, stt.st_mode & 0o7777, chunks]
                if time.time() - self.last_cp > 60:
                    self._save_checkpoint()
                if self.snaps and time.time() - self.last_snap_check > 120:
                    self.last_snap_check = time.time()
                    try:
                        self.check_snaps()
                    except RuntimeError as ex:
                        self.error = ex
                        break
                self.stats["files"] += 1
                self.stats["bytes"] += stt.st_size
            elif kind == "i":
                self.svc._progress(current=sources[si]["label"])
                chunks = self._image(sources[si])
                entries.append([si, rel, "i", stt, 0, 0, chunks])
                self.stats["images"] += 1
                self.stats["bytes"] += stt
            self.svc._progress(files=done_files)
        try:
            self._drain()
        except Exception:
            pass
        self.pool.shutdown(wait=True)
        if self.svc._cancelled() or self.error:
            self._save_checkpoint()                 # the next run continues from here
            if self.svc._cancelled():
                raise _Cancelled()
            raise self.error
        if self.snaps:
            try:
                self.check_snaps()
            except RuntimeError:
                self._save_checkpoint()
                raise
        if self.changed_count:
            self.svc._ev("warn", f"{self.changed_count:,} file{'' if self.changed_count == 1 else 's'} kept changing while being copied (the copy may not be consistent; a snapshot avoids this): "
                         + ", ".join(self.changed[:5]) + ("…" if self.changed_count > 5 else ""))
        method, method_why = self.method_summary()
        self.svc._progress(phase="Saving the version", current="")
        snap = {"v": 1, "ts": t0, "time": br.now_iso(), "job": self.job["name"], "jobId": self.job["id"], "host": socket.gethostname(),
                "kind": "backup", "sources": sources, "entries": entries,
                # the job's settings (never passwords), so Open a backup -> Add as a backup gets them back
                "settings": {k: self.job.get(k) for k in ("excludes", "schedule", "retention", "compression", "verify", "notify", "thinWhenFull", "maxBytes", "snapshot")},
                "method": method, "changed": self.changed[:200],
                "stats": {**self.stats, "skipped": self.skipped_count, "changed": self.changed_count, "seconds": round(time.time() - t0, 1)}, "skipped": self.skipped}
        sid = self.repo.write_snapshot(snap)
        self.repo.save_known()
        try:
            os.remove(self.cp_path)                 # complete: nothing to continue
        except OSError:
            pass
        return {"id": sid, "files": self.stats["files"], "images": self.stats["images"], "bytes": self.stats["bytes"], "uploaded": self.stats["uploaded"],
                "read": self.stats["read"], "reused": self.stats["reused"], "skippedCount": self.skipped_count,
                "skipped": self.skipped[:20], "seconds": round(time.time() - t0, 1),
                "method": method, "methodWhy": method_why, "changedCount": self.changed_count, "changed": self.changed[:20]}

    def _previous(self) -> dict:
        """(source base, rel) -> entry of this job's newest version, to skip unchanged files."""
        snaps = self.repo.snapshots()
        for s in snaps[:3]:
            try:
                snap = self.repo.read_snapshot(s["id"])
            except Exception:
                continue
            out = {}
            srcs = snap.get("sources", [])
            for e in snap.get("entries", []):
                if e[2] == "f" and e[0] < len(srcs) and srcs[e[0]].get("base"):
                    out[(_norm(srcs[e[0]]["base"]), e[1])] = e
            return self._with_checkpoint(out)
        return self._with_checkpoint({})

    def _with_checkpoint(self, out: dict) -> dict:
        """Add the files a skipped / interrupted run of this backup had completely stored."""
        try:
            with open(self.cp_path, encoding="utf-8") as f:
                cp = json.load(f)
        except (OSError, ValueError):
            return out
        known = self.repo.known or set()
        for k, v in (cp.get("entries") or {}).items():
            base, _, rel = k.partition("\0")
            if len(v) == 4 and all(c in known for c in v[3]):
                out[(base, rel)] = [None, rel, "f", v[0], v[1], v[2], v[3]]
                self.cp_keys.add((base, rel))
        return out

    def _save_checkpoint(self) -> None:
        """Remember the files whose data is entirely at the destination, for the next run."""
        with self.repo.known_lock:
            known = set(self.repo.known or ())
        keep = {k: v for k, v in self.cp_entries.items() if all(c in known for c in v[3])}
        if not keep:
            return
        try:
            os.makedirs(os.path.dirname(self.cp_path), exist_ok=True)
            tmp = self.cp_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"time": time.time(), "entries": keep}, f)
            os.replace(tmp, self.cp_path)
            self.repo.save_known()
        except OSError:
            pass
        self.last_cp = time.time()

    def _scan(self, si: int, top: str, rel: str, plan: list, live_top: str | None = None) -> None:
        """top is where the folder is read (a frozen copy, perhaps); live_top is where it really is."""
        live_top = (live_top or top).rstrip("\\/")
        stack = [(top, rel)]
        while stack:
            if self.svc._cancelled():
                return
            d, r = stack.pop()
            try:
                it = list(os.scandir(d))
            except OSError as e:
                self.skip(d, _oserr(e))
                continue
            it.sort(key=lambda e: e.name)
            subdirs = []
            for e in it:
                er = f"{r}/{e.name}" if r else e.name
                if self.exclude(er, e.name, f"{live_top}/{er}"):
                    continue
                try:
                    if e.is_symlink():
                        st = e.stat(follow_symlinks=False)
                        if not IS_WIN:
                            st2 = _Lnk(st, os.readlink(e.path))
                            plan.append((si, er, "l", e.path, st2))
                        continue
                    if IS_WIN and _is_junction(e):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if self.skip_dir and _norm(self._live(e.path)) == self.skip_dir:
                            continue
                        st = e.stat(follow_symlinks=False)
                        plan.append((si, er, "d", e.path, st))
                        sub_read = e.path
                        if self.mounts:
                            # another file system is mounted here: the snapshot has only its empty folder
                            lp = os.path.join(live_top, *er.split("/"))
                            if lp in self.mounts:
                                sub_read = self._frozen(lp)
                        subdirs.append((sub_read, er))
                    elif e.is_file(follow_symlinks=False):
                        plan.append((si, er, "f", e.path, e.stat(follow_symlinks=False)))
                except OSError as ex:
                    self.skip(e.path, _oserr(ex))
            stack.extend(reversed(subdirs))
            self.svc._progress(current=self._live(d), filesTotal=len(plan))

    def _submit(self, cid: str, data: bytes) -> None:
        self.slots.acquire()

        def work():
            try:
                n = self.repo.put_chunk(cid, data)
                if n and self.job.get("verify", True):
                    if self.repo.get_chunk(cid) != data:
                        raise RuntimeError("read-back mismatch")
                with self.lock:
                    self.stats["uploaded"] += n
                    if n:
                        self.stats["newChunks"] += 1
                        self.svc._progress(uploaded=self.stats["uploaded"])
            except Exception as e:
                with self.repo.known_lock:
                    self.repo.known.discard(cid)
                if not self.error:
                    self.error = RuntimeError(f"Writing to the destination failed: {e}")
            finally:
                self.slots.release()
        self.futures.append(self.pool.submit(work))
        if len(self.futures) > 256:
            self.futures = [f for f in self.futures if not f.done()]
        if time.time() - self.last_touch > 600:
            self.repo.touch_lock()
            self.repo.save_known()
            self.last_touch = time.time()

    def _drain(self) -> None:
        for f in self.futures:
            f.result()
        self.futures = []

    def _file(self, path: str, stt):
        """(chunks, stat) of one file, or None when it could not be read. From a snapshot a file is
        read once. Live (plain copy): a locked file is tried again a few times, and a file that changed
        while it was read is read again; one that never holds still is stored as read and reported."""
        frozen = self._is_frozen(path)
        for attempt in range(3):
            try:
                chunks, n = self._read(path)
            except OSError as e:
                busy = isinstance(e, PermissionError) or getattr(e, "winerror", None) in (32, 33) or e.errno in (13, 16, 26)
                if busy and not frozen and attempt < 2 and self.retry_budget > 0:
                    self.retry_budget -= 1
                    time.sleep(0.5 * (attempt + 1))
                    continue
                self.skip(path, _oserr(e) + (" (in use by another program)" if busy and not frozen and IS_WIN else ""))
                return None
            if self.svc._cancelled() or self.error:
                return None                 # stopped part-way: this file is not stored (and never counted as done)
            if frozen:
                return chunks, _Stat(n, stt.st_mtime_ns, stt.st_mode)
            try:
                now = os.stat(path)
            except OSError:
                now = None
            if now is None or (now.st_size == stt.st_size and now.st_mtime_ns == stt.st_mtime_ns and n == stt.st_size):
                return chunks, _Stat(n, stt.st_mtime_ns, stt.st_mode)
            stt = now
            if attempt < 2:
                with self.lock:                       # read it again: do not count the bytes twice
                    self.stats["read"] -= n
                time.sleep(0.3)
                continue
            self.changed_count += 1
            if len(self.changed) < 200:
                self.changed.append(path)
            return chunks, _Stat(n, 0, stt.st_mode)       # mtime 0: never taken as unchanged by the next run
        return None

    def _read(self, path: str) -> tuple[list[str], int]:
        chunks, n = [], 0
        with open(path, "rb") as f:
            while True:
                if self.svc._cancelled() or self.error:
                    return chunks, n
                data = f.read(br.CHUNK)
                if not data:
                    break
                n += len(data)
                cid = self.repo.chunk_id(data)
                chunks.append(cid)
                with self.lock:
                    self.stats["read"] += len(data)
                    self.svc._progress(bytes=self.base_bytes + self.stats["read"])
                if not self.repo.has(cid):
                    self._submit(cid, data)
        return chunks, n

    def _find_disk(self, s: dict) -> tuple[dict, dict | None]:
        inv = self.svc.app.current_inventory()
        disk = None

        def size_ok(d):        # the saved size is the drive's, or (0.9.4) the partition's when one partition is imaged
            if not s.get("size") or s.get("partNumber"):
                return True
            return d.get("size") == s["size"]
        for d in inv.get("disks", []):
            if s.get("serial") and d.get("serial") == s["serial"] and size_ok(d):
                disk = d
                break
        if disk is None:
            disk = next((d for d in inv.get("disks", []) if d["id"] == s.get("disk") and size_ok(d)), None)
        if disk is None:
            raise RuntimeError(f"The drive {s.get('label') or s.get('model') or ''} is not connected.")
        part = None
        if s.get("partNumber"):
            part = next((p for p in disk.get("partitions", []) if p.get("number") == s["partNumber"]), None)
            if part is None:
                raise RuntimeError(f"Partition {s['partNumber']} is no longer on {disk['name']}.")
        return disk, part

    def _image(self, src: dict) -> list[str]:
        app = self.svc.app
        if not app.helper_ready():
            raise RuntimeError("Backing up a whole drive reads it directly, which needs administrator rights: press Unlock, then run the backup again.")
        size, start = int(src["size"]), int(src["start"])
        chunks, pos = [], 0
        while pos < size:
            if self.svc._cancelled() or self.error:
                return chunks
            n = min(br.CHUNK, size - pos)
            r = app.helper.request("raw_read", {"disk": src["disk"], "offset": start + pos, "length": n}, timeout=300)
            data = base64.b64decode(r["data"])
            if len(data) != n:
                raise RuntimeError(f"Short read from {src['label']} at {start + pos:,}.")
            cid = self.repo.chunk_id(data)
            chunks.append(cid)
            with self.lock:
                self.stats["read"] += n
                self.svc._progress(bytes=self.base_bytes + self.stats["read"])
            if not self.repo.has(cid):
                self._submit(cid, data)
            pos += n
        return chunks


class _Stat:
    """What was really stored of a file: the bytes read, and the time stamp they belong to."""

    def __init__(self, size, mtime_ns, mode):
        self.st_size, self.st_mtime_ns, self.st_mode = size, mtime_ns, mode


def _mountpoints() -> set:
    out = set()
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                p = line.split()
                if len(p) > 1:
                    out.add(p[1].replace("\\040", " ").replace("\\011", "\t"))
    except OSError:
        pass
    return out


class _Lnk:
    def __init__(self, st, target):
        self.st_mtime_ns = st.st_mtime_ns
        self.st_mode = st.st_mode
        self.st_size = 0
        self.target = target


# -- restore -------------------------------------------------------------------------------------------------
class Restorer:
    def __init__(self, svc: Backup, repo, snap: dict, task: dict):
        self.svc, self.repo, self.snap, self.task = svc, repo, snap, task
        self.conflict = task.get("conflict") or "rename"
        self.stats = {"files": 0, "bytes": 0, "skipped": 0, "errors": 0}

    def run(self) -> dict:
        target = self.task.get("target") or "original"
        if target != "original":
            target = os.path.abspath(os.path.expanduser(target))
            os.makedirs(target, exist_ok=True)
        srcs = self.snap["sources"]
        tree = self.snap["_tree"]
        work = []      # (entry, out path)
        for it in self.task["items"]:
            si = int(it.get("src") or 0)
            rel = str(it.get("path") or "")
            src = srcs[si]
            if target == "original":
                if src["type"] == "image":
                    raise RuntimeError("Drive images are restored to a folder (as an .img file); choose a folder.")
                out_base = src["base"]
                strip = ""
            else:
                if rel:
                    strip = rel.rsplit("/", 1)[0] if "/" in rel else ""
                    out_base = target
                else:
                    strip = ""
                    out_base = os.path.join(target, _safe_name(src.get("label") or "Backup")) if src["type"] == "path" and src.get("dir") else target
            if rel:
                match = [e for e in self.snap["entries"] if e[0] == si and (e[1] == rel or e[1].startswith(rel + "/"))]
            else:
                match = [e for e in self.snap["entries"] if e[0] == si]
            for e in match:
                r = e[1][len(strip) + 1:] if strip else e[1]
                work.append((e, os.path.join(out_base, *r.split("/"))))
        total = sum(e[3] for e, _ in work if e[2] in ("f", "i"))
        self.svc._progress(phase="Restoring", filesTotal=sum(1 for e, _ in work if e[2] in ("f", "i")), bytesTotal=total)
        done = 0
        dir_times = []
        for e, out in work:
            if self.svc._cancelled():
                raise _Cancelled()
            kind = e[2]
            try:
                if kind == "d":
                    os.makedirs(out, exist_ok=True)
                    dir_times.append((out, e[4]))
                elif kind == "l":
                    if not IS_WIN and not os.path.lexists(out):
                        os.makedirs(os.path.dirname(out), exist_ok=True)
                        os.symlink(e[7], out)
                elif kind in ("f", "i"):
                    done += 1
                    self.svc._progress(current=out, files=done)
                    self._write(e, out)
            except _Cancelled:
                raise
            except OSError as ex:
                self.stats["errors"] += 1
                if self.stats["errors"] <= 20:
                    self.svc._ev("warn", f"Could not restore {out}: {_oserr(ex)}")
        for d, mt in reversed(dir_times):
            try:
                os.utime(d, ns=(mt, mt))
            except OSError:
                pass
        self.stats["where"] = "the original locations" if target == "original" else target
        return self.stats

    def _write(self, e: list, out: str) -> None:
        if os.path.lexists(out):
            if self.conflict == "skip":
                self.stats["skipped"] += 1
                return
            if self.conflict == "rename":
                stem, ext = os.path.splitext(out)
                stamp = time.strftime("%Y-%m-%d %H%M", time.localtime(self.snap["ts"]))
                out = f"{stem} (restored {stamp}){ext}"
                k = 2
                while os.path.lexists(out):
                    out = f"{stem} (restored {stamp} {k}){ext}"
                    k += 1
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        tmp = out + ".dwrestore"
        zero_ids = set()
        try:
            with open(tmp, "wb") as f:
                for cid in e[6] or []:
                    if self.svc._cancelled():
                        raise _Cancelled()
                    if e[2] == "i" and cid in zero_ids:
                        f.seek(br.CHUNK, os.SEEK_CUR)
                        self.stats["bytes"] += br.CHUNK
                        continue
                    data = self.repo.get_chunk(cid)
                    if e[2] == "i" and not data.strip(b"\0"):
                        zero_ids.add(cid)
                        f.seek(len(data), os.SEEK_CUR)
                    else:
                        f.write(data)
                    self.stats["bytes"] += len(data)
                    self.svc._progress(bytes=self.stats["bytes"])
                f.truncate(e[3])
            if e[2] == "f":
                os.utime(tmp, ns=(e[4], e[4]))
                if not IS_WIN and e[5]:
                    os.chmod(tmp, e[5])
            os.replace(tmp, out)
            self.stats["files"] += 1
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise


# -- helpers ---------------------------------------------------------------------------------------------------
def _dir_total(tree: dict, src: int, rel: str) -> tuple[int, int]:
    size = count = 0
    stack = [rel]
    while stack:
        r = stack.pop()
        for e in tree.get((src, r), []):
            if e[2] == "d":
                stack.append(e[1])
            else:
                size += e[3] or 0
                count += 1
    return size, count


def _label_of(p: str) -> str:
    b = os.path.basename(os.path.normpath(p))
    return b or p


def _safe_name(n: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", n).strip(" .") or "item"


def _is_junction(e) -> bool:
    try:
        return e.is_junction()
    except (AttributeError, OSError):
        return False


def _oserr(e: OSError) -> str:
    if isinstance(e, PermissionError):
        return "access denied (in use or protected)"
    if isinstance(e, FileNotFoundError):
        return "it disappeared while backing up"
    return e.strerror or str(e)


def _size(n) -> str:
    n = float(n or 0)
    for u in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1000 or u == "TB":
            return f"{n:.0f} {u}" if u == "bytes" else f"{n:.1f} {u}"
        n /= 1000
    return f"{n:.1f} TB"


def _dur(s: float) -> str:
    """'45 s', '2 min 05 s' (under 3 minutes: to the second), '23 min', '1h 05m', '3 days'"""
    if s < 180:
        m, sec = divmod(max(0, int(s)), 60)
        return f"{m} min {sec:02d} s" if m else f"{sec} s"
    m = int(round(s / 60))
    if m < 60:
        return f"{m} min"
    if m < 24 * 60:
        return f"{m // 60}h {m % 60:02d}m"
    d = int(round(s / 86400))
    return f"{d} day{'' if d == 1 else 's'}"


def _when(ts) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "?"


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None


def _has(mod: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(mod) is not None


def _has_crypto() -> bool:
    return _has("cryptography")
