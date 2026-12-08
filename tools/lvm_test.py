"""LVM snapshot backups, for real (0.9.5). Needs Linux, lvm2, passwordless sudo and loop devices (the
Linux build machine); run as an ordinary user:   python tools/lvm_test.py

Builds a throw-away volume group on a loop file, installs the snapshot tool, then: the method shown
before a backup (LVM here, plain copy on the system's ext4), a backup that holds the files as they
were when it started although they change meanwhile, nothing left behind afterwards (also after
Skip, and after a crash), and a snapshot that fills up: the run fails and saves nothing."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import getpass

here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, here)
import dw_backup as B  # noqa: E402
import dw_lvm  # noqa: E402
import dw_snap  # noqa: E402
from diskworks import EventLog  # noqa: E402

fails = 0
VG = "dwtestvg"
MNT = "/mnt/dwlvmtest"


def check(cond, what):
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


def sudo(cmd, ok=True):
    r = subprocess.run("sudo " + cmd, shell=True, capture_output=True, text=True)
    if ok and r.returncode != 0:
        print(f"   [{cmd}] -> {r.returncode}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


class FakeApp:
    def __init__(self, sd):
        self.sd = sd
        self.log = EventLog(100)
        self.stop = threading.Event()
        self.windows = []
        self.tray = None
        self.helper = None
        self.lines = []

    def info(self, m): self.lines.append(m)
    def current_inventory(self): return {"disks": []}
    def helper_ready(self): return False


def wait(svc, timeout=300):
    t0 = time.time()
    time.sleep(0.3)
    while (svc.queue or svc.state.get("running")) and time.time() - t0 < timeout:
        time.sleep(0.1)
    return [e["msg"] for e in svc.events.since(0)]


def snaps_left():
    return [x for x in sudo("lvs --noheadings -o lv_name " + VG).split() if x.startswith("dwsnap")]


def mounts_left():
    return [x for x in (os.listdir(dw_lvm.MOUNTS) if os.path.isdir(dw_lvm.MOUNTS) else [])]


user = getpass.getuser()
tmp = tempfile.mkdtemp(prefix="dwlvm-")
img = os.path.join(tmp, "pv.img")
loop = ""
try:
    # 1000 MiB volume group, 200 MiB volume: the snapshot gets as much room as the volume is large
    subprocess.run(["truncate", "-s", "1000M", img], check=True)
    loop = sudo(f"losetup -f --show {img}")
    sudo(f"pvcreate -y {loop}"); sudo(f"vgcreate {VG} {loop}"); sudo(f"lvcreate -y -L 200M -n data {VG}")
    sudo(f"mkfs.ext4 -q -F /dev/{VG}/data"); sudo(f"mkdir -p {MNT}"); sudo(f"mount /dev/{VG}/data {MNT}"); sudo(f"chown {user} {MNT}")
    src = os.path.join(MNT, "docs")
    os.makedirs(os.path.join(src, "sub"))
    with open(os.path.join(src, "a.txt"), "w") as f:
        f.write("before the snapshot\n" * 100)
    with open(os.path.join(src, "sub", "b.bin"), "wb") as f:
        f.write(os.urandom(3 * 2**20))
    subprocess.run(["sync"])

    sudo(f"{sys.executable} -c \"import sys; sys.path.insert(0, '{here}'); import dw_lvm; dw_lvm.install('{user}')\"")
    modes = sudo(f"stat -c '%a %U' {dw_lvm.TOOL} {dw_lvm.SUDOERS}").split("\n")
    rule = sudo(f"cat {dw_lvm.SUDOERS}")
    check(dw_lvm.installed(fresh=True) and modes == ["755 root", "440 root"] and f"{user} ALL=(root) NOPASSWD: {dw_lvm.TOOL}" in rule,
          f"installed: a root-owned tool and a sudo rule for this user and this tool only ({modes})")
    check(dw_lvm.request("ping").get("root") is True, "the tool runs as root through sudo, without a password")
    for op, arg in (("delete", "data"), ("delete", "../x"), ("status", "dwsnapZZZZZZZZ"), ("create", "relative/path"), ("format", "")):
        try:
            dw_lvm.request(op, arg)
            check(False, f"refused: {op} {arg}")
        except RuntimeError as e:
            check(True, f"refused: {op} {arg!r} ({e})")
    check("data" in sudo("lvs --noheadings -o lv_name " + VG), "the real volume is untouched by those")

    sd = os.path.join(tmp, "state"); dst = os.path.join(tmp, "dest"); plain_src = os.path.join(tmp, "plain")
    os.makedirs(sd); os.makedirs(dst); os.makedirs(plain_src)
    with open(os.path.join(plain_src, "p.txt"), "w") as f:
        f.write("plain")
    app = FakeApp(sd)
    svc = B.Backup(app)
    ms = svc.snap_method([src, plain_src])["methods"]
    check(ms[0]["method"] == "lvm" and ms[0]["name"] == "LVM snapshot", f"before it starts: {ms[0]['volume']} -> {ms[0]['name']}")
    check(ms[1]["method"] == "plain" and "LVM" in ms[1]["why"], f"before it starts: {ms[1]['volume']} -> {ms[1]['name']}, because {ms[1]['why']}")

    j = {"name": "LVM", "sources": [{"type": "path", "path": src}, {"type": "path", "path": plain_src}], "dest": {"kind": "folder", "path": dst},
         "schedule": {"freq": "manual"}, "snapshot": True}
    jid = svc.save({"job": j})["job"]["id"]
    real_create = dw_snap.create
    seen = {}

    def create_then_change(sd_, p_):
        s_ = real_create(sd_, p_)
        seen["snap"] = dict(s_)
        seen["during"] = snaps_left()
        seen["ro"] = "ro" in sudo(f"findmnt -n -o OPTIONS {s_['frozen']}").split(",")
        try:
            open(os.path.join(s_["frozen"], "docs", "write-test"), "w").close()
            seen["writable"] = True
        except OSError:
            seen["writable"] = False
        with open(os.path.join(src, "a.txt"), "w") as f:      # the live files change right after the snapshot
            f.write("AFTER the snapshot\n" * 100)
        with open(os.path.join(src, "new-after.txt"), "w") as f:
            f.write("did not exist yet")
        os.remove(os.path.join(src, "sub", "b.bin"))
        return s_
    dw_snap.create = create_then_change
    svc.enqueue({"kind": "backup", "job": jid, "why": "now"}); wait(svc)
    dw_snap.create = real_create
    st = svc.job(jid)["state"]
    res = st.get("lastResult") or {}
    log = [e["msg"] for e in st.get("log") or []]
    check(not st.get("lastError") and res.get("method") == "mixed", f"backup done; method: snapshot where possible ({st.get('lastError')}, {res.get('method')}, {res.get('methodWhy')})")
    check(any("LVM snapshot" in m for m in log) and any("Plain copy" in m for m in log), f"the log names the method per volume ({[m for m in log if 'Method' in m]})")
    check(seen.get("ro") and seen.get("writable") is False and len(seen.get("during") or []) == 1, "during the backup: one snapshot, mounted read-only, not writable")
    out = os.path.join(tmp, "out")
    v = svc.versions("job:" + jid, True)["versions"][0]
    svc.enqueue({"kind": "restore", "handle": "job:" + jid, "sid": v["id"], "items": [{"src": 0, "path": ""}, {"src": 1, "path": ""}], "target": out, "conflict": "overwrite"}); wait(svc)
    got = {}
    for dp, _dn, fn in os.walk(out):
        for n in fn:
            got[n] = os.path.join(dp, n)
    a = open(got["a.txt"]).read() if "a.txt" in got else ""
    check(a.startswith("before the snapshot") and "b.bin" in got and os.path.getsize(got["b.bin"]) == 3 * 2**20 and "new-after.txt" not in got and "p.txt" in got,
          f"the backup holds the volume as it was at the snapshot: old contents, the deleted file, not the new one ({sorted(got)})")
    check(not snaps_left() and not mounts_left(), f"afterwards no snapshot and no mount remain ({snaps_left()}, {mounts_left()})")

    # Skip mid-backup
    def create_then_cancel(sd_, p_):
        s_ = real_create(sd_, p_)
        seen["during2"] = snaps_left()
        svc.cancel()
        return s_
    dw_snap.create = create_then_cancel
    n_before = len(svc.versions("job:" + jid, True)["versions"])
    svc.enqueue({"kind": "backup", "job": jid, "why": "now"}); wait(svc)
    dw_snap.create = real_create
    check(len(seen.get("during2") or []) == 1 and not snaps_left() and not mounts_left() and len(svc.versions("job:" + jid, True)["versions"]) == n_before,
          f"skipped mid-backup: the snapshot is removed, no version saved ({snaps_left()})")

    # a crash leaves one behind: gone at the next start
    s = real_create(sd, src)
    check(len(snaps_left()) == 1 and dw_snap.sweep(sd) == 1 and not snaps_left() and not mounts_left(), "a snapshot left behind by a crash is removed at the next start")

    # the snapshot fills up: more changes on the volume than it has room for
    sudo(f"lvextend -L 900M {VG}/data"); sudo(f"resize2fs /dev/{VG}/data")       # now under 100 MiB free in the group
    pr = dw_lvm.request("probe", src)

    def create_then_overflow(sd_, p_):
        s_ = real_create(sd_, p_)
        seen["warn"] = s_.get("warn")
        with open(os.path.join(MNT, "churn.bin"), "wb") as f:      # ~120 MiB of new data on the live volume
            for _ in range(120):
                f.write(os.urandom(2**20))
            f.flush(); os.fsync(f.fileno())
        subprocess.run(["sync"])
        return s_
    dw_snap.create = create_then_overflow
    with open(os.path.join(src, "c.txt"), "w") as f:
        f.write("changed so there is something to back up")
    svc.enqueue({"kind": "backup", "job": jid, "why": "now"}); wait(svc)
    dw_snap.create = real_create
    st = svc.job(jid)["state"]
    print(f"   (volume group free space was {pr.get('vgFree', 0) // 2**20} MiB)")
    check(bool(seen.get("warn")), f"a small snapshot is warned about ({seen.get('warn')})")
    check("did not last" in (st.get("lastError") or "") and len(svc.versions("job:" + jid, True)["versions"]) == n_before,
          f"the snapshot filled up: the run fails and saves nothing ({(st.get('lastError') or 'no error')[:110]})")
    check(not snaps_left() and not mounts_left(), "and the dead snapshot is removed too")

    # no room at all: plain copy, with the reason
    os.remove(os.path.join(MNT, "churn.bin"))
    sudo(f"lvextend -l +100%FREE {VG}/data")
    m = svc.snap_method([src])["methods"][0]
    check(m["method"] == "plain" and "free space" in m["why"], f"no free space in the volume group: {m['name']}, because {m['why']}")
    svc.enqueue({"kind": "backup", "job": jid, "why": "now"}); wait(svc)
    st = svc.job(jid)["state"]
    check(not st.get("lastError") and st["lastResult"].get("method") == "plain", f"and the backup still runs, as a plain copy ({st.get('lastError')})")
finally:
    sudo(f"{sys.executable} -c \"import sys; sys.path.insert(0, '{here}'); import dw_lvm; dw_lvm.uninstall()\"", ok=False)
    check(not os.path.exists(dw_lvm.TOOL) and "No such file" in subprocess.run(f"sudo ls {dw_lvm.SUDOERS}", shell=True, capture_output=True, text=True).stderr,
          "removed: no tool and no sudo rule are left")
    sudo(f"umount {MNT}", ok=False); sudo(f"vgremove -f {VG}", ok=False)
    if loop:
        sudo(f"losetup -d {loop}", ok=False)
    shutil.rmtree(tmp, ignore_errors=True)
print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
