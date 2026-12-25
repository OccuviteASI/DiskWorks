"""Backup unit checks (no network, no admin): AWS SigV4 against the published example, retention
thinning, exclusions, the schedule, and full backup -> change -> backup -> restore -> delete
version -> check rounds through the real service on a folder destination, plain and encrypted.

    python tools/backup_unit.py
Optional live destinations (servers you run yourself), any of:
    DW_SFTP=host:port:user:password   DW_SMB=server:share:user:password   DW_S3=endpoint:region:bucket:access:secret
"""
import datetime as dt
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time

here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, here)
import dw_backup as B  # noqa: E402
import dw_backup_dest as bd  # noqa: E402
import dw_backup_repo as br  # noqa: E402
from diskworks import EventLog  # noqa: E402

fails = 0


def check(cond, what):
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


# -- SigV4: the GET Object example from the S3 documentation ("Signature Calculations ... Header") ----------
h = bd.sigv4_headers("GET", "https://examplebucket.s3.amazonaws.com/test.txt", "us-east-1", "AKIAIOSFODNN7EXAMPLE",
                     "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", hashlib.sha256(b"").hexdigest(), {"Range": "bytes=0-9"},
                     now=dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc))
check(h["authorization"].endswith("Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"), "SigV4 matches the AWS example")

# -- retention ------------------------------------------------------------------------------------------------
now = time.mktime((2026, 12, 3, 12, 0, 0, 0, 0, -1))
snaps = [{"id": f"s{i}", "ts": now - i * 3600, "pinned": False} for i in range(0, 24 * 120)]   # hourly for 120 days
keep, drop = br.retention_plan(snaps, {"hours": 24, "days": 30, "weeks": 52, "months": 0}, now)
check(len(keep) + len(drop) == len(snaps) and "s0" in keep, "retention keeps the newest")
check(len([k for k in keep if int(k[1:]) <= 24]) == 25, "every version of the last 24 hours")
days = {time.strftime("%Y-%m-%d", time.localtime(now - int(k[1:]) * 3600)) for k in keep}
check(29 <= len(days) <= 47, f"about one per day for 30 days, then weekly ({len(days)} days kept)")
check(all(int(k[1:]) <= 24 * 7 * 52 for k in keep), "nothing older than the weekly window")
snaps[-1]["pinned"] = True
keep2, _ = br.retention_plan(snaps, {"hours": 24, "days": 30, "weeks": 52}, now)
check(snaps[-1]["id"] in keep2, "a locked version is never thinned")
keep3, _ = br.retention_plan(snaps, {"hours": 24, "days": 30, "weeks": 52, "maxVersions": 10}, now)
check(len(keep3) == 11, f"max versions 10 (+1 locked) -> {len(keep3)}")
keep4, _ = br.retention_plan(snaps, {"hours": 0, "days": 0, "weeks": 0, "months": -1}, now)
check(len(keep4) == 6, f"monthly forever: one per month + the locked one ({len(keep4)})")

keep5, _ = br.retention_plan(snaps, {"hours": 24, "days": 30, "weeks": -1}, now)
weeks = {"%d-%02d" % dt.date.fromtimestamp(x["ts"]).isocalendar()[:2] for x in snaps}
check(len([k for k in keep5 if int(k[1:]) > 24 * 40]) >= 10 and len(keep5) <= 25 + 31 + len(weeks) + 1, f"Time Machine: weekly forever ({len(keep5)} kept)")

# -- exclusions --------------------------------------------------------------------------------------------------
ex = br.Excluder(["*.tmp", "node_modules", "Videos/*.mkv", "# comment"])
check(ex("a/b/x.tmp", "x.tmp") and ex("p/node_modules", "node_modules") and ex("Videos/a.mkv", "a.mkv"), "exclusions match")
check(not ex("Other/a.mkv", "a.mkv") and not ex("a/x.txt", "x.txt"), "exclusions leave the rest")

# -- schedule ---------------------------------------------------------------------------------------------------------
base = time.mktime((2026, 12, 3, 10, 0, 0, 0, 0, -1))
j = {"created": base, "schedule": {"freq": "daily", "at": "12:00"}, "state": {}}
check(B.next_due(j) == base + 2 * 3600, "daily: first run at the next 12:00")
j["state"] = {"lastSuccess": base + 2 * 3600}
check(B.next_due(j) == base + 26 * 3600, "daily: then the next day")
j = {"created": base, "schedule": {"freq": "hourly", "every": 4}, "state": {"lastSuccess": base}}
check(B.next_due(j) == base + 4 * 3600 - 60, "every 4 hours")
j["state"].update({"lastRun": base + 5 * 3600, "lastError": "x"})
check(B.next_due(j) == base + 5 * 3600 + B.RETRY_AFTER, "failed run retried after 15 min")
j = {"created": base, "schedule": {"freq": "weekly", "at": "09:30", "day": 0}, "state": {}}   # 2026-12-03 is a Thursday
due = B.next_due(j)
check(time.localtime(due).tm_wday == 0 and time.strftime("%H:%M", time.localtime(due)) == "09:30", "weekly: Monday 09:30")
check(B.next_due({"schedule": {"freq": "manual"}}) is None, "manual never due")
jc = {"created": base, "firstRunAt": base + 180, "schedule": {"freq": "hourly", "every": 1}, "state": {"lastRun": base + 200, "lastCancel": base + 300}}
check(B.next_due(jc) == base + 300 + 3600 - 60, "cancelled first backup: not again until the next hour")
jc["state"].update({"lastSuccess": base - 7200})
check(B.next_due(jc) == base + 300 + 3600 - 60, "cancelled later backup: not again until the next hour")
check(B.next_due({"created": base, "firstRunAt": base + 180, "schedule": {"freq": "weekly"}, "state": {}}) == base + 180, "a new job's first backup: 3 minutes after it is made")
check(B.next_due({"created": base, "firstRunAt": base + 180, "schedule": {"freq": "manual"}, "state": {}}) is None, "... unless it is manual")


# -- the same chunk from many upload threads at once (duplicate files; Windows refused the second replace) ----
tmpc = tempfile.mkdtemp(prefix="dwchunk-")
repo = br.Repo(bd.FolderDest({"kind": "folder", "path": tmpc}), None, None).create(False)
data = os.urandom(1 << 20)
cid = repo.chunk_id(data)
res, errs = [], []


def _put():
    try:
        res.append(repo.put_chunk(cid, data))
    except Exception as e:
        errs.append(repr(e))


ts = [threading.Thread(target=_put) for _ in range(16)]
[t.start() for t in ts]
[t.join() for t in ts]
check(not errs and sum(1 for r in res if r) == 1 and repo.get_chunk(cid) == data, f"one chunk from 16 threads: written once, no errors {errs[:1]}")
shutil.rmtree(tmpc, ignore_errors=True)


# -- compression levels (0.8.5) ---------------------------------------------------------------------------------
tmpz = tempfile.mkdtemp(prefix="dwzst-")
rz = br.Repo(bd.FolderDest({"kind": "folder", "path": tmpz}), None, None).create(False)
sample = b"".join(open(f, "rb").read() for f in sorted(os.listdir(os.path.dirname(B.__file__))) if f.endswith(".py") for f in [os.path.join(os.path.dirname(B.__file__), f)])[:3 * 2**20]
sizes = {}
for name, lvl in B.COMPRESSION.items():
    rz.level = lvl
    blob = rz.encode(sample, b"x")
    sizes[name] = len(blob)
    assert rz.decode(blob, b"x") == sample
check(sizes["smallest"] < sizes["smaller"] < sizes["standard"] < len(sample) * 0.5,
      f"compression levels: standard {sizes['standard']:,} > smaller {sizes['smaller']:,} > smallest {sizes['smallest']:,} (of {len(sample):,})")
rnd = os.urandom(1 << 20)
check(len(rz.encode(rnd, b"x")) <= len(rnd) + 5, "incompressible data is stored as it is")
shutil.rmtree(tmpz, ignore_errors=True)


# -- volumes: found again by id at a new mount point; an absent drive is never its empty mount point ---------------
tmpv = tempfile.mkdtemp(prefix="dwvol-")
os.makedirs(os.path.join(tmpv, "mntA"))
os.makedirs(os.path.join(tmpv, "mntB", "Backups"))
inv_a = {"disks": [{"name": "sdz", "serial": "S1", "partitions": [{"number": 1, "uuid": "U-1", "label": "USB", "mountpoints": [os.path.join(tmpv, "mntA")]}]}]}
inv_b = {"disks": [{"name": "sdz", "serial": "S1", "partitions": [{"number": 1, "uuid": "U-1", "label": "USB", "mountpoints": [os.path.join(tmpv, "mntB")]}]}]}
inv_none = {"disks": [{"name": "sda", "partitions": [{"number": 1, "uuid": "SYS", "mountpoints": ["/"]}]}]}
vol = B.volume_of(os.path.join(tmpv, "mntA", "Backups"), B.volume_roots(inv_a))
check(vol and vol["key"] == "U-1" and vol["rel"] == "Backups", "destination remembers its drive")
check(B.resolve_path(os.path.join(tmpv, "mntA", "Backups"), vol, B.volume_roots(inv_b)) == os.path.join(tmpv, "mntB", "Backups"), "drive found at its new mount point")
check(B.resolve_path(os.path.join(tmpv, "mntA", "Backups"), vol, B.volume_roots(inv_none)) is None, "unplugged drive: not its empty mount point")
stale = {"disks": [{"name": "sdz", "serial": "S1", "partitions": [{"number": 1, "uuid": "U-1", "label": "USB", "mountpoints": [os.path.join(tmpv, "gone")]}]}]}
check(B.resolve_path(os.path.join(tmpv, "mntA", "Backups"), vol, B.volume_roots(stale)) is None,
      "drive list older than the unplug (root gone): not connected, not 'backup missing'")
check(B.mount_signature() != "", f"attached-drive fingerprint readable ({B.mount_signature()[:40]}...)")
shutil.rmtree(tmpv, ignore_errors=True)


# -- the service on a folder ----------------------------------------------------------------------------------------
class FakeApp:
    def __init__(self, sd):
        self.sd = sd
        self.log = EventLog(100)
        self.stop = threading.Event()
        self.windows = []
        self.tray = None
        self.helper = None

    def info(self, m):
        self.lines = getattr(self, "lines", []) + [m]

    def current_inventory(self):
        return {"disks": []}

    def helper_ready(self):
        return False


def wait(svc, timeout=60):
    t0 = time.time()
    time.sleep(0.2)
    while (svc.queue or svc.state.get("running")) and time.time() - t0 < timeout:
        time.sleep(0.1)
    return [e["msg"] for e in svc.events.since(0)]


def tree_digest(root):
    out = {}
    for dp, _dn, fn in os.walk(root):
        for n in fn:
            p = os.path.join(dp, n)
            with open(p, "rb") as f:
                out[os.path.relpath(p, root)] = (hashlib.sha256(f.read()).hexdigest(), int(os.path.getmtime(p)))
    return out


def roundtrip(dest: dict, secret: str, encrypt: bool, tag: str):
    tmp = tempfile.mkdtemp(prefix="dwbk-")
    try:
        sd = os.path.join(tmp, "state")
        os.makedirs(sd)
        src = os.path.join(tmp, "src")
        os.makedirs(os.path.join(src, "docs", "deep"))
        os.makedirs(os.path.join(src, "node_modules"))
        with open(os.path.join(src, "docs", "a.txt"), "w") as f:
            f.write("hello " * 1000)
        with open(os.path.join(src, "docs", "deep", "big.bin"), "wb") as f:
            f.write(os.urandom(9 * 2**20 + 123))
        with open(os.path.join(src, "zeros.bin"), "wb") as f:
            f.write(b"\0" * (8 * 2**20))
        with open(os.path.join(src, "node_modules", "skip.js"), "w") as f:
            f.write("x")
        with open(os.path.join(src, "x.tmp"), "w") as f:
            f.write("x")
        if dest.get("kind") == "folder":
            dest = {"kind": "folder", "path": os.path.join(tmp, "dest")}
            os.makedirs(dest["path"])
        app = FakeApp(sd)
        svc = B.Backup(app)
        job = {"name": f"Test {tag}", "sources": [{"type": "path", "path": src}], "dest": dest, "secret": secret,
               "excludes": ["node_modules", "*.tmp"], "schedule": {"freq": "manual"}, "encrypt": encrypt,
               "password": "correct horse" if encrypt else "", "verify": True}
        r = svc.save({"job": job})
        jid = r["job"]["id"]
        svc.enqueue({"kind": "backup", "job": jid, "why": "now"})
        ev = wait(svc)
        st = svc.job(jid)["state"]
        check(not st.get("lastError") and st.get("versions") == 1, f"[{tag}] first backup ({ev[-1]})")
        check(not any(job["name"] in m for m in getattr(app, "lines", [])), f"[{tag}] the backup's run is not in the main Log tab")
        log = st.get("log") or []
        check(any("backup started" in e["msg"] for e in log) and any("backed up" in e["msg"] for e in log), f"[{tag}] the backup's own log has the run ({len(log)} entries)")
        res = st["lastResult"]
        check(res["files"] == 3, f"[{tag}] 3 files, exclusions applied ({res['files']})")
        up1 = res["uploaded"]
        # unchanged: nothing new
        time.sleep(1.1)
        svc.enqueue({"kind": "backup", "job": jid, "why": "now"})
        wait(svc)
        res2 = svc.job(jid)["state"]["lastResult"]
        check(res2["uploaded"] == 0 and res2["read"] == 0, f"[{tag}] unchanged files are not read again ({res2['read']} read)")
        # change part of the big file: only that chunk is stored
        p = os.path.join(src, "docs", "deep", "big.bin")
        with open(p, "r+b") as f:
            f.seek(5 * 2**20)
            f.write(b"CHANGED")
        os.utime(p, (time.time() + 5, time.time() + 5))
        old_a = open(os.path.join(src, "docs", "a.txt")).read()
        with open(os.path.join(src, "docs", "a.txt"), "w") as f:
            f.write("new contents")
        svc.enqueue({"kind": "backup", "job": jid, "why": "now"})
        wait(svc)
        res3 = svc.job(jid)["state"]["lastResult"]
        check(0 < res3["uploaded"] < 5 * 2**20, f"[{tag}] a changed 4 MiB chunk only ({res3['uploaded']:,} bytes stored)")
        handle = "job:" + jid
        vs = svc.versions(handle, True)["versions"]
        check(len(vs) == 3, f"[{tag}] three versions listed")
        oldest = vs[-1]["id"]
        srcs = svc.browse(handle, oldest, -1, "")["sources"]
        items = svc.browse(handle, oldest, 0, "docs")["items"]
        check([i["name"] for i in items] == ["deep", "a.txt"] and items[0]["size"] == 9 * 2**20 + 123, f"[{tag}] browse a version")
        # restore the oldest version of docs/a.txt to the original place, keeping both
        svc.enqueue({"kind": "restore", "handle": handle, "sid": oldest, "items": [{"src": 0, "path": "docs/a.txt"}], "target": "original", "conflict": "rename"})
        ev = wait(svc)
        restored = [n for n in os.listdir(os.path.join(src, "docs")) if n.startswith("a (restored")]
        check(len(restored) == 1 and open(os.path.join(src, "docs", restored[0])).read() == old_a, f"[{tag}] restore old version next to the current one")
        # restore everything of the oldest version to a folder and compare with the source as it was
        out = os.path.join(tmp, "out")
        svc.enqueue({"kind": "restore", "handle": handle, "sid": vs[0]["id"], "items": [{"src": 0, "path": ""}], "target": out, "conflict": "overwrite"})
        wait(svc)
        os.remove(os.path.join(src, "docs", restored[0]))
        a, b = tree_digest(os.path.join(out, "src")), tree_digest(src)
        for k in ("node_modules/skip.js", "x.tmp"):
            b.pop(k.replace("/", os.sep), None)
        check(a == b, f"[{tag}] full restore equals the source (contents + times)")
        if a != b:
            print("   restored-only:", {k: v for k, v in a.items() if b.get(k) != v}, "\n   source-only:", {k: v for k, v in b.items() if a.get(k) != v})
        # lock, delete a version, check
        svc.pin(handle, vs[1]["id"], True)
        check(svc.versions(handle, True)["versions"][1]["pinned"], f"[{tag}] lock a version")
        svc.enqueue({"kind": "forget", "handle": handle, "sids": [oldest]})
        ev = wait(svc)
        check(len(svc.versions(handle, True)["versions"]) == 2 and "freed" in ev[-1], f"[{tag}] delete a version + clean up ({ev[-1]})")
        svc.enqueue({"kind": "check", "handle": handle, "full": True})
        ev = wait(svc)
        check("healthy" in ev[-1], f"[{tag}] full check ({ev[-1]})")
        if dest.get("kind") == "folder" and not encrypt:
            # storage limit: far below what the backup needs -> every old unlocked version goes, the newest and locked stay
            with open(os.path.join(src, "docs", "a.txt"), "a") as f:
                f.write(" more")
            svc.job(jid)["maxBytes"] = 1
            svc.enqueue({"kind": "backup", "job": jid, "why": "now"})
            ev = wait(svc)
            left = svc.versions(handle, True)["versions"]
            check(len(left) == 2 and left[1]["pinned"] and any("limit" in m for m in ev), f"[{tag}] storage limit: oldest removed, newest + locked kept ({len(left)})")
            st = svc.job(jid)["state"]
            check(st.get("storeBytes", 0) > 0, f"[{tag}] measured size {st.get('storeBytes')}")
            svc.job(jid)["maxBytes"] = 0
            vs = left
        if encrypt:
            # wrong password, and the right one, through Open a backup
            store = bd.sub(dest if dest.get("kind") != "folder" else dest, svc.job(jid)["store"])
            try:
                svc.open_store({"dest": store, "secret": secret, "password": "wrong"})
                check(False, f"[{tag}] wrong password refused")
            except br.WrongPassword:
                check(True, f"[{tag}] wrong password refused")
            o = svc.open_store({"dest": store, "secret": secret, "password": "correct horse"})
            check(len(svc.versions(o["handle"], True)["versions"]) == 2, f"[{tag}] open with the password")
            # nothing readable in plain at the destination
            if dest.get("kind") == "folder":
                blob = b"".join(open(os.path.join(dp, n), "rb").read() for dp, _d, fn in os.walk(dest["path"]) for n in fn)
                check(b"hello hello" not in blob and b"a.txt" not in blob and b"new contents" not in blob, f"[{tag}] no plain names or data stored")
        else:
            o = svc.open_store({"dest": dest, "secret": secret})       # the parent: finds the one store inside
            vv = svc.versions(o["handle"], True)["versions"]
            svc.enqueue({"kind": "restore", "handle": o["handle"], "sid": vv[0]["id"], "items": [{"src": 0, "path": "docs/a.txt"}],
                         "target": os.path.join(tmp, "out-open"), "conflict": "overwrite"})
            wait(svc)
            check(any(m.startswith("Backup: Restored") for m in getattr(app, "lines", [])), f"[{tag}] a restore from Open a backup goes to the main Log tab")
            check(o.get("handle") and len(svc.versions(o["handle"], True)["versions"]) == 2, f"[{tag}] Open a backup finds the store")
        if dest.get("kind") == "folder" and not encrypt:
            # plug-in trigger: the drive goes away, comes back, the last backup is over an hour old -> a backup starts
            j0 = svc.job(jid)
            j0["schedule"] = {"freq": "manual", "onConnect": True}
            j0["dest"]["vol"] = {"key": "U-9", "rel": "", "label": "USB"}
            mount = dest["path"]
            app.current_inventory = lambda: {"disks": [{"name": "sys", "partitions": [{"number": 1, "uuid": "SYS", "mountpoints": ["/"]}]}]}
            svc._tick()
            check(svc.avail[jid] is False and not svc.queue, f"[{tag}] drive away: not available, nothing queued")
            app.current_inventory = lambda: {"disks": [{"name": "u", "partitions": [{"number": 1, "uuid": "U-9", "mountpoints": [mount]}]}]}
            svc._tick()
            check(not svc.queue, f"[{tag}] connected again within an hour: no new backup")
            j0["state"]["lastSuccess"] -= 2 * 3600
            app.current_inventory = lambda: {"disks": [{"name": "sys", "partitions": [{"number": 1, "uuid": "SYS", "mountpoints": ["/"]}]}]}
            svc._tick()
            app.current_inventory = lambda: {"disks": [{"name": "u", "partitions": [{"number": 1, "uuid": "U-9", "mountpoints": [mount]}]}]}
            svc._tick()
            check(any(t.get("why") == "connected" for t in svc.queue) or svc.state.get("why") == "connected", f"[{tag}] connected after an hour: backup starts")
            wait(svc)
            check(svc.job(jid)["state"].get("lastSuccess", 0) > time.time() - 60, f"[{tag}] connected backup ran")
        # remove keeping the data -> add back (same job, history) ; and adopt the store via Open a backup
        if dest.get("kind") == "folder":
            before = svc.job(jid)
            svc.delete_job(jid)
            check(not any(x["id"] == jid for x in svc.jobs) and svc.removed and svc.removed[-1]["id"] == jid, f"[{tag}] removed with data kept: remembered")
            svc.readd(jid)
            back = svc.job(jid)
            check(back["store"] == before["store"] and back["state"].get("versions") == before["state"].get("versions") and not svc.removed,
                  f"[{tag}] added back with the same backup and history")
            svc.enqueue({"kind": "backup", "job": jid, "why": "now"})
            ev = wait(svc)
            check("backed up" in ev[-1] and svc.job(jid)["state"]["versions"] >= before["state"]["versions"], f"[{tag}] added back: backs up into the same versions ({ev[-1][:50]})")
            # adopt: as if on another computer
            svc.delete_job(jid)
            svc.removed.clear()
            o2 = svc.open_store({"dest": dest, "password": "correct horse" if encrypt else ""})
            r2 = svc.adopt(o2["handle"])
            nj = svc.job(r2["job"]["id"])
            check(nj["store"] == before["store"] and nj["encrypt"] == encrypt and nj["state"]["versions"] >= 2 and not r2["missing"]
                  and [s["path"] for s in nj["sources"]] == [src], f"[{tag}] Open a backup -> added as a backup (same folder, sources from the newest version)")
            svc.enqueue({"kind": "backup", "job": nj["id"], "why": "now"})
            ev = wait(svc)
            check("backed up" in ev[-1] and "0 bytes new" in ev[-1], f"[{tag}] adopted backup continues: nothing new to store ({ev[-1][-40:]})")
            jid = nj["id"]
        # stop and delete: every file of this backup's store goes, the job goes, nothing beside it is touched
        store = svc.job(jid)["store"]
        store_cfg = bd.sub(dest, store)
        root = bd.open_dest(dest, secret, sd)
        root.put("keep-me.txt", b"not part of the backup")
        svc.destroy(jid)
        ev = wait(svc)
        check(not any(x["id"] == jid for x in svc.jobs) and "Deleted the backup" in ev[-1], f"[{tag}] stop and delete: job gone ({ev[-1][:70]})")
        left = (os.listdir(store_cfg["path"]) if os.path.isdir(store_cfg["path"]) else []) if dest.get("kind") == "folder" \
            else bd.open_dest(store_cfg, secret, sd).all_files()
        check(not left, f"[{tag}] stop and delete: nothing left of the backup ({len(left)} files)")
        check(root.get("keep-me.txt") == b"not part of the backup", f"[{tag}] stop and delete: other files at the destination untouched")
        root.delete("keep-me.txt")
        app.stop.set()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# -- 0.8.5 jobs move back to Standard compression; new jobs default to it (0.8.6) --------------------------------
tmpm = tempfile.mkdtemp(prefix="dwmig-")
with open(os.path.join(tmpm, "backup-jobs.json"), "w") as f:
    json.dump({"version": 1, "jobs": [{"id": "a", "name": "A", "compression": "smaller"}, {"id": "b", "name": "B", "compression": "smallest"},
                                      {"id": "c", "name": "Downloads → Backups"}, {"id": "d", "name": "Mine → Here", "named": True}]}, f)
am = FakeApp(tmpm)
sm = B.Backup(am)
check([j.get("compression") for j in sm.jobs][:2] == ["standard", "smallest"], "0.8.5's automatic Smaller -> Standard; a deliberate Smallest stays")
check([j["name"] for j in sm.jobs][2:] == ["Downloads", "Mine → Here"], "automatic 'Source → Destination' names become the source; saved names stay")
sm._save()
check(json.load(open(os.path.join(tmpm, "backup-jobs.json")))["version"] == 2, "job file version 2 (migrated once)")
am.stop.set()
shutil.rmtree(tmpm, ignore_errors=True)

# -- tray tooltip and the failure alert (0.8.4) -------------------------------------------------------------------
check(B._dur(20) == "20 s" and B._dur(125) == "2 min 05 s" and B._dur(179) == "2 min 59 s" and B._dur(23 * 60) == "23 min" and B._dur(3900) == "1h 05m" and B._dur(3 * 86400) == "3 days", "durations")
tmpa = tempfile.mkdtemp(prefix="dwalert-")
try:
    os.makedirs(os.path.join(tmpa, "state"))
    os.makedirs(os.path.join(tmpa, "src"))
    with open(os.path.join(tmpa, "src", "f.txt"), "w") as f:
        f.write("x")
    blocker = os.path.join(tmpa, "afile")
    open(blocker, "w").close()
    appa = FakeApp(os.path.join(tmpa, "state"))
    appa.show_windows = lambda: None
    class Tray:
        said = []
        def notify(self, m): Tray.said.append(m)
        def __getattr__(self, n): return lambda *a, **k: None
    appa.tray = Tray()
    said = Tray.said
    sa = B.Backup(appa)
    alerts = []
    sa._alert = lambda name, err: alerts.append(name)
    r = sa.save({"job": {"name": "Docs", "sources": [{"type": "path", "path": os.path.join(tmpa, "src")}],
                         "dest": {"kind": "folder", "path": os.path.join(tmpa, "dest")}, "schedule": {"freq": "hourly", "every": 2}}})
    jid = r["job"]["id"]
    tip = sa.tooltip_text()
    check(tip.startswith("Next backup: Docs in ") and ("2 min" in tip or "3 min" in tip), f"tooltip before the first backup: {tip!r}")
    sa.job(jid)["dest"] = {"kind": "folder", "path": os.path.join(blocker, "sub", "dest")}      # unreachable -> fails
    for _ in range(2):
        sa.enqueue({"kind": "backup", "job": jid, "why": "schedule"})
        wait(sa)
    check(alerts == ["Docs"], f"a failing backup alerts once, not on every retry ({alerts})")
    check("Last backup failed: Docs" in sa.tooltip_text(), "tooltip says it failed")
    check(len(said) == 1 and "failed" in said[0], f"and notifies once, not on every retry ({len(said)})")
    sa.job(jid)["dest"] = {"kind": "folder", "path": os.path.join(tmpa, "dest")}
    sa.enqueue({"kind": "backup", "job": jid, "why": "now"})
    wait(sa)
    tip = sa.tooltip_text()
    check("failed" not in tip and "in 1h 5" in tip, f"after a success: next in about 2 hours ({tip!r})")
    check(len(said) == 2 and said[1].startswith("First backup finished."), f"the first finished backup is announced ({said[1:]})")
    for why in ("schedule", "connected", "now"):
        with open(os.path.join(tmpa, "src", "f.txt"), "a") as f:
            f.write(why)
        time.sleep(1.1)
        sa.enqueue({"kind": "backup", "job": jid, "why": why})
        wait(sa)
    check(len(said) == 2 and sa.job(jid)["state"]["versions"] == 4, f"later backups finish quietly: scheduled, drive plugged in, Back up now ({len(said) - 2} notifications for 3 backups)")
    real_read = B.Runner._read

    def unreadable(self, path):
        if path.endswith("locked.dat"):
            raise PermissionError(13, "Permission denied")
        return real_read(self, path)
    B.Runner._read = unreadable
    with open(os.path.join(tmpa, "src", "locked.dat"), "w") as f:
        f.write("y")
    for _ in range(2):
        with open(os.path.join(tmpa, "src", "f.txt"), "a") as f:
            f.write("z")
        time.sleep(1.1)
        sa.enqueue({"kind": "backup", "job": jid, "why": "schedule"})
        wait(sa)
    B.Runner._read = real_read
    check(len(said) == 3 and "could not be read" in said[2], f"a file that cannot be read is reported when it first happens, not again every backup ({len(said) - 2} for 2 backups)")
    os.remove(os.path.join(tmpa, "src", "locked.dat"))
    sa.job(jid)["dest"] = {"kind": "folder", "path": os.path.join(blocker, "sub", "dest")}
    sa.enqueue({"kind": "backup", "job": jid, "why": "now"})
    wait(sa)
    check(alerts == ["Docs", "Docs"], "a new failure after a success alerts again")
    sa.destroy(jid)
    ev = wait(sa)
    check(any(x["id"] == jid for x in sa.jobs) and "nothing was deleted" in ev[-1], f"stop and delete with the destination away: job kept, nothing deleted ({ev[-1][:60]})")
    appa.stop.set()
finally:
    shutil.rmtree(tmpa, ignore_errors=True)

# -- a skipped first backup continues where it stopped (0.8.19) ------------------------------------------------------
tmpr = tempfile.mkdtemp(prefix="dwresume-")
try:
    os.makedirs(os.path.join(tmpr, "state"))
    srcr = os.path.join(tmpr, "src")
    os.makedirs(srcr)
    for i in range(30):
        with open(os.path.join(srcr, f"f{i:02d}.bin"), "wb") as f:
            f.write(os.urandom(300_000))
    appr = FakeApp(os.path.join(tmpr, "state"))
    sr = B.Backup(appr)
    jr = sr.save({"job": {"name": "Resume", "sources": [{"type": "path", "path": srcr}], "dest": {"kind": "folder", "path": os.path.join(tmpr, "dest")},
                          "schedule": {"freq": "manual"}}})["job"]["id"]
    real_file = B.Runner._file
    calls = {"n": 0}

    def skip_after_ten(self, path, size):
        calls["n"] += 1
        out = real_file(self, path, size)
        if calls["n"] == 10:
            self.svc.cancel_flag.set()           # the user clicks Skip this backup
        return out
    B.Runner._file = skip_after_ten
    sr.enqueue({"kind": "backup", "job": jr, "why": "now"})
    ev = wait(sr)
    B.Runner._file = real_file
    check("skipped" in ev[-1] and not sr.job(jr)["state"].get("versions"), f"first backup skipped after 10 files ({ev[-1][:50]})")
    starts = []
    real_progress = sr._progress

    def watch_progress(**kw):
        if kw.get("phase") == "Backing up":
            starts.append((kw.get("bytes"), kw.get("bytesTotal")))
        real_progress(**kw)
    sr._progress = watch_progress
    sr.enqueue({"kind": "backup", "job": jr, "why": "now"})
    ev = wait(sr)
    sr._progress = real_progress
    check(starts and starts[0] == (10 * 300_000, 30 * 300_000), f"the continued backup starts at 33 %, not 0 % (bytes, total = {starts[:1]})")
    res = sr.job(jr)["state"]["lastResult"]
    check(any("Continuing where the last backup stopped: 10 files" in m for m in ev), f"second run continues: {[m for m in ev if 'Continuing' in m]}")
    check(res["files"] == 30 and res["read"] == 20 * 300_000, f"... reads only the 20 files left ({res['read']:,} bytes read)")
    out = os.path.join(tmpr, "out")
    v = sr.versions("job:" + jr, True)["versions"][0]
    sr.enqueue({"kind": "restore", "handle": "job:" + jr, "sid": v["id"], "items": [{"src": 0, "path": ""}], "target": out, "conflict": "overwrite"})
    wait(sr)
    check(tree_digest(os.path.join(out, "src")) == tree_digest(srcr), "the continued backup restores every file intact")
    check(not any(n.endswith(".partial.json") for n in os.listdir(sr.cache_dir)), "the checkpoint is gone once the backup completed")
    appr.stop.set()
finally:
    shutil.rmtree(tmpr, ignore_errors=True)

roundtrip({"kind": "folder"}, "", False, "folder")
try:
    import cryptography  # noqa: F401
    roundtrip({"kind": "folder"}, "", True, "folder+encrypted")
except ImportError:
    print("skip encrypted round trip (pip install cryptography)")

if os.environ.get("DW_SFTP"):
    host, port, user, pw, *path = os.environ["DW_SFTP"].split(":")
    roundtrip({"kind": "sftp", "host": host, "port": int(port), "user": user, "path": (path[0] if path else f"bk-{os.getpid()}")}, pw, True, "sftp")
if os.environ.get("DW_SMB"):
    server, share, user, pw = os.environ["DW_SMB"].split(":")
    roundtrip({"kind": "smb", "server": server, "share": share, "user": user, "path": f"run{os.getpid()}"}, pw, False, "smb")
if os.environ.get("DW_S3"):
    ep, region, bucket, access, secret = os.environ["DW_S3"].split("|")
    roundtrip({"kind": "s3", "endpoint": ep, "region": region, "bucket": bucket, "accessKey": access, "prefix": f"run{os.getpid()}"}, secret, True, "s3")

print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
