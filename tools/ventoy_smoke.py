"""End-to-end Ventoy test on a throwaway test disk (Linux loop device / Windows VHD).

    python tools/ventoy_smoke.py <port> --vhd <image path> <MB> [--fake-gh <dir>] [--style gpt]

1. starts DiskWorks headless, unlocks, creates + attaches a test disk
2. looks up the latest Ventoy release, downloads it, checks it (sha256.txt)
3. installs Ventoy, probes it, updates it (the data partition must not change)
4. if the data partition can be mounted: adds a file as an "ISO", lists it, removes it
5. detaches the test disk
--fake-gh serves <dir>/latest.json and <dir>/v<ver>/{sha256.txt, ventoy-<ver>-linux.tar.gz}
locally instead of GitHub (offline runs).
"""
import functools
import hashlib
import http.server
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

port = int(sys.argv[1])
vhd = sys.argv[sys.argv.index("--vhd") + 1]
size_mb = int(sys.argv[sys.argv.index("--vhd") + 2])
style = sys.argv[sys.argv.index("--style") + 1] if "--style" in sys.argv else "mbr"
here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env = dict(os.environ)
if "--fake-gh" in sys.argv:
    d = sys.argv[sys.argv.index("--fake-gh") + 1]
    srv = socketserver.TCPServer(("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=d))
    srv.RequestHandlerClass.log_message = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env["DISKWORKS_VENTOY_API"] = f"http://127.0.0.1:{srv.server_address[1]}/latest.json"
    env["DISKWORKS_VENTOY_DL"] = f"http://127.0.0.1:{srv.server_address[1]}"
proc = subprocess.Popen([sys.executable, os.path.join(here, "diskworks.py"), "--no-open", "--port", str(port)], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
base = f"http://127.0.0.1:{port}"
FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def get(path):
    with urllib.request.urlopen(base + path, timeout=60) as r:
        return json.loads(r.read().decode())


def post(path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body or {}).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode())


def wait_job():
    seq, t0 = 0, time.time()
    while time.time() - t0 < 900:
        ev = get(f"/api/image/events?since={seq}")
        for e in ev["events"]:
            seq = e["seq"]
            if e["type"] == "note":
                print("   note:", e["msg"])
            elif e["type"] == "done":
                return e
        time.sleep(0.3)
    raise SystemExit("job timed out")


def data_hash(dev, start, count):
    h = hashlib.sha256()
    with open(dev, "rb") as f:
        f.seek(start * 512)
        left = count * 512
        while left:
            b = f.read(min(left, 8 << 20))
            h.update(b)
            left -= len(b)
    return h.hexdigest()


try:
    for _ in range(80):
        try:
            get("/api/ping")
            break
        except Exception:
            time.sleep(0.25)
    post("/api/helper/start")
    t0 = time.time()
    while time.time() - t0 < 180:
        st = get("/api/status")["helper"]
        if st["state"] in ("ready", "failed"):
            break
        time.sleep(0.5)
    print("helper:", st["state"])
    if os.path.exists(vhd):
        os.remove(vhd)
    r = post("/api/dev/vhd", {"action": "create", "path": vhd, "sizeMB": size_mb})
    print("test disk:", r)
    disk_id = r["disk"]
    time.sleep(2)

    print("release")
    s = post("/api/ventoy/check")
    ver = (s.get("latest") or {}).get("version")
    check(bool(ver), f"latest Ventoy release: {ver} {s.get('latest')}")
    if ver not in s.get("cached", []):
        post("/api/ventoy/fetch", {"version": ver})
        while get("/api/ventoy/status")["download"]["phase"] in ("downloading", "unpacking"):
            time.sleep(0.3)
    s = get("/api/ventoy/status")
    check(ver in s["cached"], f"downloaded and verified: {s['cached']} {s['download'].get('error') or ''}")

    print("install")
    p = post("/api/ventoy/probe", {"disk": disk_id})
    check(p.get("ventoy") is False, f"blank test disk has no Ventoy: {p}")
    check("error" in post("/api/ventoy/install", {"disk": disk_id, "version": ver, "style": style}), "refused without confirm")
    check("error" in post("/api/ventoy/install", {"disk": disk_id, "version": "9.9.9", "style": style, "confirm": True}), "refused for a version not downloaded")
    post("/api/ventoy/install", {"disk": disk_id, "version": ver, "style": style, "confirm": True})
    e = wait_job()
    check(e.get("ok"), f"installed: {e.get('result') or e.get('error')}")
    time.sleep(1.5)
    p = post("/api/ventoy/probe", {"disk": disk_id})
    check(p.get("ventoy") and p.get("version") == ver and p.get("style") == style and p.get("dataFs") == "exfat", f"probe: {p}")

    print("update")
    t = next(t for t in get("/api/image/targets")["targets"] if t["id"] == disk_id)
    dev = ("/dev/" + t["name"]) if sys.platform.startswith("linux") else None
    before = data_hash(dev, p["dataStart"], p["dataSectors"]) if dev else None
    post("/api/ventoy/update", {"disk": disk_id, "version": ver, "confirm": True})
    e = wait_job()
    check(e.get("ok") and e["result"].get("from") == ver, f"updated: {e.get('result') or e.get('error')}")
    if dev:
        check(data_hash(dev, p["dataStart"], p["dataSectors"]) == before, "the data partition is byte-for-byte unchanged")

    print("ISOs")
    time.sleep(1.5)
    t = next(t for t in get("/api/image/targets")["targets"] if t["id"] == disk_id)
    p1 = next(x for x in t["partitions"] if x["number"] == 1)
    if not p1.get("mount"):
        r = post("/api/access/open", {"part": p1["id"]})
        print("   open:", r)
        time.sleep(1)
        t = next(t for t in get("/api/image/targets")["targets"] if t["id"] == disk_id)
        p1 = next(x for x in t["partitions"] if x["number"] == 1)
    if not p1.get("mount") and "--fuse" in sys.argv:      # test machines whose kernel lacks exFAT
        mp = tempfile.mkdtemp(prefix="vtoy-")
        print("   exfat-fuse:", subprocess.run(["mount.exfat-fuse", "/dev/" + t["name"] + "p1", mp], capture_output=True, text=True).returncode)
        get("/api/inventory?refresh=1")
        t = next(t for t in get("/api/image/targets")["targets"] if t["id"] == disk_id)
        p1 = next(x for x in t["partitions"] if x["number"] == 1)
        fuse_mp = mp
    if not p1.get("mount"):
        print("   (the data partition could not be mounted here; ISO checks skipped)")
    else:
        m = p1["mount"]
        L = get("/api/ventoy/isos?mount=" + urllib.request.quote(m))
        check(L.get("files") == [] and L.get("free", 0) > 0, f"empty to start: {L}")
        src = os.path.join(tempfile.mkdtemp(), "test-utility.iso")
        with open(src, "wb") as f:
            f.write(os.urandom(30 << 20))
        sha = hashlib.sha256(open(src, "rb").read()).hexdigest()
        r = post("/api/ventoy/isos/add", {"mount": m, "path": src, "fs": "exfat"})
        while get("/api/ventoy/copy").get("running"):
            time.sleep(0.2)
        c = get("/api/ventoy/copy")
        check(c.get("sha256") == sha and not c.get("error"), f"copied with matching SHA-256: {c.get('error') or c.get('sha256', '')[:16]}")
        L = get("/api/ventoy/isos?mount=" + urllib.request.quote(m))
        check([f["rel"] for f in L["files"]] == ["test-utility.iso"], f"listed: {L['files']}")
        check("error" in post("/api/ventoy/isos/add", {"mount": m, "path": src}), "a second copy of the same name is refused")
        check("error" in post("/api/ventoy/isos/remove", {"mount": m, "rel": "../../etc/passwd"}), "remove outside the drive is refused")
        check("error" in post("/api/ventoy/isos/remove", {"mount": "/etc", "rel": "passwd"}), "a folder that is not a mounted partition is refused")
        L = post("/api/ventoy/isos/remove", {"mount": m, "rel": "test-utility.iso"})
        check(L.get("files") == [], f"removed: {L.get('files')}")
        post("/api/access/close", {"part": p1["id"]})
        if "--fuse" in sys.argv:
            subprocess.run(["umount", fuse_mp])
finally:
    try:
        print("detach:", post("/api/dev/vhd", {"action": "detach", "path": vhd}))
    except Exception as ex:
        print("detach failed:", ex)
    proc.terminate()
    try:
        out = proc.communicate(timeout=10)[0]
    except Exception:
        out = ""
print()
if FAILS:
    print(f"RESULT: {len(FAILS)} check(s) failed")
    sys.exit(1)
print("RESULT: all checks passed")
