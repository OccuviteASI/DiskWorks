"""0.9.5 checks.   python tools/vss_unit.py
Everywhere: the skip list takes full paths (what the Browse buttons add); the shadow-copy agent's
script and task are well formed; frozen paths map back to live ones.
On Windows as an administrator (the build machine): the real thing. Install the agent and its task,
make a shadow copy through it, back up a file another program holds locked, restore it, and remove
everything again."""
import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time
import xml.dom.minidom

here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, here)
import dw_backup as B  # noqa: E402
import dw_backup_repo as br  # noqa: E402
import dw_vss  # noqa: E402
from diskworks import EventLog  # noqa: E402

IS_WIN = sys.platform == "win32"
fails = 0


def check(cond, what):
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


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


def wait(svc, timeout=180):
    t0 = time.time()
    time.sleep(0.3)
    while (svc.queue or svc.state.get("running")) and time.time() - t0 < timeout:
        time.sleep(0.1)
    return [e["msg"] for e in svc.events.since(0)]


# -- skip list: full paths ------------------------------------------------------------------------------------
if IS_WIN:
    ex = br.Excluder([r"C:\Users\me\Docs\big.iso", r"c:\users\me\docs\Old Stuff" + "\\", r"\\nas\share\x.bin", r"D:\Video\*.mkv", "*.tmp"])
    check(ex("big.iso", "big.iso", r"C:\Users\me\Docs/big.iso") and ex("Old Stuff", "Old Stuff", r"C:\Users\me\Docs/Old Stuff"), "a picked file and a picked folder are skipped (any letter case)")
    check(not ex("sub/big.iso", "big.iso", r"C:\Users\me\Docs/sub/big.iso") and not ex("big.iso", "big.iso", r"E:\Other/big.iso"), "only that one file: the same name elsewhere is still backed up")
    check(ex("x.bin", "x.bin", r"\\nas\share/x.bin") and ex("a.mkv", "a.mkv", r"D:\Video/a.mkv") and not ex("a.mkv", "a.mkv", r"D:\Video/sub/a.mp4"), "a share path, and a full path with a wildcard")
else:
    ex = br.Excluder(["/home/me/Docs/big.iso", "/home/me/Docs/Old Stuff/", "/srv/video/*.mkv", "*.tmp"])
    check(ex("big.iso", "big.iso", "/home/me/Docs/big.iso") and ex("Old Stuff", "Old Stuff", "/home/me/Docs/Old Stuff"), "a picked file and a picked folder are skipped")
    check(not ex("sub/big.iso", "big.iso", "/home/me/Docs/sub/big.iso") and not ex("big.iso", "big.iso", "/mnt/other/big.iso"), "only that one file: the same name elsewhere is still backed up")
    check(ex("a.mkv", "a.mkv", "/srv/video/a.mkv") and not ex("a.mp4", "a.mp4", "/srv/video/a.mp4"), "a full path with a wildcard")
check(ex("a/b.tmp", "b.tmp", "/x/a/b.tmp") and ex("a/b.tmp", "b.tmp") and not ex("a/b.txt", "b.txt"), "names and patterns work as before, with or without the full path")
old = br.Excluder(["/Videos/*.mkv", "Videos/raw"])
check(old("Videos/a.mkv", "a.mkv", "/data/Videos/a.mkv") and old("Videos/raw", "raw", "/data/Videos/raw"), "paths from a source's top still work, also written with a leading slash")

tmp = tempfile.mkdtemp(prefix="dwvss-")
try:
    sd = os.path.join(tmp, "state"); src = os.path.join(tmp, "src"); dst = os.path.join(tmp, "dest")
    for d in (sd, os.path.join(src, "keep"), os.path.join(src, "drop me"), dst):
        os.makedirs(d)
    for rel, data in (("keep/a.txt", b"a" * 5000), ("keep/secret.bin", b"s" * 7000), ("drop me/x.txt", b"x"), ("drop me/y.txt", b"y"), ("secret.bin", b"top")):
        with open(os.path.join(src, *rel.split("/")), "wb") as f:
            f.write(data)
    app = FakeApp(sd)
    svc = B.Backup(app)
    r = svc.save({"job": {"name": "Skip test", "sources": [{"type": "path", "path": src}], "dest": {"kind": "folder", "path": dst},
                          "excludes": [os.path.join(src, "keep", "secret.bin"), os.path.join(src, "drop me")], "schedule": {"freq": "manual"}}})
    jid = r["job"]["id"]
    svc.enqueue({"kind": "backup", "job": jid, "why": "now"})
    wait(svc)
    v = svc.versions("job:" + jid, True)["versions"][0]
    snap = svc._snapshot("job:" + jid, v["id"])
    names = sorted(e[1] for e in snap["entries"] if e[2] == "f")
    check(names == ["keep/a.txt", "secret.bin"], f"a backup leaves out the picked file and folder, and nothing else ({names})")

    # -- the agent: text only (any system) ------------------------------------------------------------------
    script = dw_vss.agent_script(r"C:\Users\O'Neil\AppData\Local\DiskWorks")
    check("$req = 'C:\\Users\\O''Neil\\AppData\\Local\\DiskWorks" + os.sep + "vss-request.json'" in script and "__REQUEST__" not in script, "the agent's request path is baked in, quotes escaped")
    check("Invoke-Expression" not in script and "iex " not in script.lower() and "Start-Process" not in script and "& $" not in script, "the agent runs nothing that a request names")
    check("'^[A-Za-z]:\\\\$'" in script and "'^[0-9a-f]{32}$'" in script and "-notcontains $id" in script, "it checks the drive letter, the request id, and deletes only shadow copies it made")
    doc = xml.dom.minidom.parseString(dw_vss.task_xml("S-1-5-21-1-2-3-1001").encode("utf-16"))
    g = lambda t: doc.getElementsByTagName(t)[0].firstChild.data  # noqa: E731
    check(g("RunLevel") == "HighestAvailable" and g("UserId") == "S-1-5-21-1-2-3-1001" and g("Command").lower().endswith("powershell.exe")
          and "vss-agent.ps1" in g("Arguments") and not doc.getElementsByTagName("Triggers"), "the task: elevated, for this user, on demand only, runs the agent script")
    sh = {"id": "{x}", "device": r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy7", "volume": "C:\\"}
    fp = dw_vss.frozen_path(sh, r"C:\Users\me\mail.pst")
    check(fp == r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy7\Users\me\mail.pst" and dw_vss.live_path([None, sh], fp) == r"C:\Users\me\mail.pst"
          and dw_vss.frozen_path(sh, "C:\\") == sh["device"] + "\\" and dw_vss.live_path([sh], r"D:\x") == r"D:\x", "frozen paths and back")
    if not IS_WIN:
        check(dw_vss.installed() is False and svc.overview()["vss"] == {"supported": False, "installed": False}, "not Windows: the option is not offered")
        try:
            svc.vss_install()
            check(False, "not Windows: refused")
        except RuntimeError:
            check(True, "not Windows: installing is refused with a reason")

    # -- the real thing (Windows, administrator) ---------------------------------------------------------------
    import ctypes
    admin = IS_WIN and bool(ctypes.windll.shell32.IsUserAnAdmin())
    if IS_WIN and not admin:
        print("note: not an administrator here, the live shadow-copy test is skipped")
    if admin:
        user = f"{os.environ.get('USERDOMAIN') or ''}\\{os.environ.get('USERNAME') or ''}"
        try:
            dw_vss.install(sd, user)
            dw_vss.forget_cache()
            check(dw_vss.installed(fresh=True) and os.path.isfile(dw_vss.script_path()), "installed: the script and the task exist")
            try:
                dw_vss.install(sd, "OTHER\\someone")
                check(False, "an approval given as another account is refused")
            except RuntimeError as e:
                check("runs as" in str(e), "an approval given as another account is refused")
            via = "the scheduled task"
            try:
                r = dw_vss.request(sd, "ping", timeout=60)
            except RuntimeError as e:
                print(f"note: the task did not answer on this machine ({e}); testing the agent script directly")
                os.environ["DISKWORKS_VSS_DIRECT"] = "1"
                via = "the agent run directly (the task could NOT be exercised here)"
                r = dw_vss.request(sd, "ping", timeout=60)
            check(r.get("admin") is True, f"the agent answers, elevated, through {via}")
            for bad, kw in (("create", {"volume": "C:\\Windows"}), ("create", {"volume": "..\\"}), ("delete", {"id": "{00000000-0000-0000-0000-000000000000}"}), ("format", {})):
                try:
                    dw_vss.request(sd, bad, timeout=60, **kw)
                    check(False, f"refused: {bad} {kw}")
                except RuntimeError as e:
                    check(True, f"refused: {bad} {kw} ({e})")

            lsrc = os.path.join(tmp, "live"); ldst = os.path.join(tmp, "ldest")
            os.makedirs(lsrc); os.makedirs(ldst)
            body = os.urandom(300000)
            with open(os.path.join(lsrc, "open.pst"), "wb") as f:
                f.write(body)
            with open(os.path.join(lsrc, "plain.txt"), "wb") as f:
                f.write(b"plain")
            k = ctypes.windll.kernel32
            k.CreateFileW.restype = ctypes.c_void_p
            hnd = k.CreateFileW(ctypes.c_wchar_p(os.path.join(lsrc, "open.pst")), 0xC0000000, 0, None, 3, 0, None)   # no sharing at all
            check(hnd not in (None, ctypes.c_void_p(-1).value), "another program holds a file open, exclusively")
            try:
                open(os.path.join(lsrc, "open.pst"), "rb").close()
                check(False, "the live file cannot be read")
            except OSError:
                check(True, "the live file cannot be read")
            j = {"name": "In use", "sources": [{"type": "path", "path": lsrc}], "dest": {"kind": "folder", "path": ldst}, "schedule": {"freq": "manual"}}
            jid = svc.save({"job": j})["job"]["id"]
            svc.enqueue({"kind": "backup", "job": jid, "why": "now"}); wait(svc)
            res = svc.job(jid)["state"]["lastResult"]
            check(res["files"] == 1 and res.get("skippedCount") == 1, f"without the option the open file is skipped ({res['files']} file, {res.get('skippedCount')} skipped)")
            saved = svc.job(jid)
            svc.save({"job": {**j, "id": jid, "vss": True}})
            check(svc.job(jid).get("vss") is True, "the option is saved with the backup")
            svc.enqueue({"kind": "backup", "job": jid, "why": "now"}); ev = wait(svc)
            st = svc.job(jid)["state"]
            res = st["lastResult"]
            log = [e["msg"] for e in st.get("log") or []]
            check(any("is frozen for this backup" in m for m in log), f"the drive was frozen ({[m for m in log if 'rozen' in m]})")
            check(res["files"] == 2 and not res.get("skippedCount"), f"with the option the open file is backed up ({res['files']} files, {res.get('skippedCount')} skipped)")
            out = os.path.join(tmp, "out")
            v = svc.versions("job:" + jid, True)["versions"][0]
            svc.enqueue({"kind": "restore", "handle": "job:" + jid, "sid": v["id"], "items": [{"src": 0, "path": ""}], "target": out, "conflict": "overwrite"}); wait(svc)
            got = None
            for dp, _dn, fn in os.walk(out):
                if "open.pst" in fn:
                    with open(os.path.join(dp, "open.pst"), "rb") as f:
                        got = f.read()
            check(got == body, "restored: the open file's contents are exact")
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\DiskWorks\Vss") as key:
                    left = winreg.QueryInfoKey(key)[1]
            except OSError:
                left = 0
            check(left == 0, f"the shadow copy is deleted when the backup ends ({left} left)")
            k.CloseHandle(ctypes.c_void_p(hnd))
        finally:
            dw_vss.uninstall()
            dw_vss.forget_cache()
        check(not dw_vss.installed(fresh=True) and not os.path.exists(dw_vss.script_path()), "removed: no task and no script are left")
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
