"""Linux LVM snapshots for backups (0.9.5): the counterpart of dw_vss.py.

A folder on an LVM logical volume (Ubuntu Server's default layout) is backed up from a snapshot of
that volume: the files as they were at one instant, so nothing is copied half-written.

Creating a snapshot needs root, and scheduled backups run without it. After ONE approval:

  /usr/local/libexec/diskworks-snapshot   a small root-owned tool (Python, standard library only)
  /etc/sudoers.d/diskworks-snapshot       lets this one user run exactly that tool without a password

The tool can: say whether a path is on LVM and how much room there is (probe), create a snapshot of
the volume a path is on and mount it read-only under /run/diskworks-snap/, report on, delete, or
delete all of the snapshots it made (names dwsnap<8 hex>; it touches no other volume). The
snapshot takes 90 % of the volume group's free space, at most the size of the volume. When more
than that changes on the volume during the backup, LVM invalidates the snapshot: the backup stops
and saves nothing (dw_backup checks before it writes a version).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

IS_LINUX = sys.platform.startswith("linux")
TOOL = "/usr/local/libexec/diskworks-snapshot"
SUDOERS = "/etc/sudoers.d/diskworks-snapshot"
MOUNTS = "/run/diskworks-snap"

TOOL_SOURCE = r'''#!/usr/bin/python3 -I
# DiskWorks snapshot tool. Installed by DiskWorks (Backup > Use a snapshot). Runs as root through
# sudo for one user. It only ever creates, reports on and removes LVM snapshots named dwsnap<8 hex>,
# mounted read-only under /run/diskworks-snap. Nothing from its arguments is executed.
import json, os, re, secrets, subprocess, sys

MOUNTS = "/run/diskworks-snap"
NAME = re.compile(r"^dwsnap[0-9a-f]{8}$")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "LVM_SUPPRESS_FD_WARNINGS": "1"}


def run(cmd, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True, env=ENV, timeout=300)
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else cmd[0] + " failed")
    return r.stdout


def out(obj):
    print(json.dumps(obj))
    sys.exit(0)


def probe(path):
    if not path.startswith("/") or "\0" in path or not os.path.exists(path):
        raise RuntimeError("Not a path on this computer.")
    line = run(["findmnt", "-n", "-o", "SOURCE,TARGET,FSTYPE", "-T", path]).strip().split()
    if len(line) < 3:
        raise RuntimeError("Its file system was not found.")
    dev, target, fs = line[0], line[1], line[2]
    dev = dev.split("[")[0]
    info = {"lvm": False, "mount": target, "fs": fs, "device": dev}
    if not dev.startswith("/dev/"):
        info["why"] = "it is on %s, not on a disk volume" % fs
        return info
    kind = run(["lsblk", "-n", "-d", "-o", "TYPE", dev], check=False).strip()
    if kind != "lvm":
        info["why"] = "it is not on an LVM volume (a plain %s partition has no snapshots)" % fs
        return info
    f = run(["lvs", "--noheadings", "--nosuffix", "--units", "b", "--separator", "|", "-o", "vg_name,lv_name,lv_size,vg_free,lv_attr,origin", dev]).strip().split("|")
    vg, lv, size, free, attr, origin = [x.strip() for x in f[:6]]
    if origin or attr[:1] in ("s", "S"):
        info["why"] = "it is a snapshot itself"
        return info
    if attr[:1] in ("V", "t"):
        info["why"] = "it is a thin volume, which this version does not snapshot"
        return info
    info.update({"lvm": True, "vg": vg, "lv": lv, "lvSize": int(size), "vgFree": int(free)})
    if int(free) < max(64 * 2**20, int(size) // 100):
        info["lvm"] = False
        info["why"] = "its volume group %s has too little free space for a snapshot (%d MiB free)" % (vg, int(free) // 2**20)
    return info


def mine():
    rows = run(["lvs", "--noheadings", "--separator", "|", "-o", "vg_name,lv_name,lv_attr,snap_percent"]).splitlines()
    res = []
    for r in rows:
        f = [x.strip() for x in r.split("|")]
        if len(f) >= 4 and NAME.match(f[1]):
            res.append({"vg": f[0], "name": f[1], "attr": f[2], "percent": f[3]})
    return res


def remove(s):
    mp = os.path.join(MOUNTS, s["name"])
    if os.path.ismount(mp):
        if subprocess.run(["umount", mp], capture_output=True, env=ENV).returncode != 0:
            run(["umount", "-l", mp], check=False)
    try:
        os.rmdir(mp)
    except OSError:
        pass
    run(["lvremove", "-f", "%s/%s" % (s["vg"], s["name"])])


def create(path):
    info = probe(path)
    if not info.get("lvm"):
        raise RuntimeError(info.get("why") or "no snapshot is possible there")
    if len(mine()) >= 4:
        raise RuntimeError("too many DiskWorks snapshots exist already")
    name = "dwsnap" + secrets.token_hex(4)
    want = int(info["vgFree"] * 0.9)
    size = ["-L", "%db" % info["lvSize"]] if want >= info["lvSize"] else ["-l", "90%FREE"]
    run(["lvcreate", "-y", "-s", "-n", name] + size + ["%s/%s" % (info["vg"], info["lv"])])
    s = {"vg": info["vg"], "name": name}
    mp = os.path.join(MOUNTS, name)
    try:
        os.makedirs(MOUNTS, mode=0o755, exist_ok=True)
        os.chmod(MOUNTS, 0o755)
        os.mkdir(mp, 0o755)
        opts = "ro,nosuid,nodev" + (",nouuid" if info["fs"] == "xfs" else "")
        run(["mount", "-t", info["fs"], "-o", opts, "/dev/%s/%s" % (info["vg"], name), mp])
    except Exception:
        try:
            remove(s)
        except Exception:
            pass
        raise
    res = {"ok": True, "id": name, "frozen": mp, "live": info["mount"], "bytes": min(want, info["lvSize"]), "lvSize": info["lvSize"]}
    if res["bytes"] < info["lvSize"] // 10:
        res["warn"] = "the snapshot has room for only %d MiB of changes (under 10 %% of the volume); a busy system may fill it" % (res["bytes"] // 2**20)
    return res


def main():
    if os.geteuid() != 0:
        raise RuntimeError("this tool must run as root (through sudo)")
    op = sys.argv[1] if len(sys.argv) > 1 else ""
    arg = sys.argv[2] if len(sys.argv) > 2 else ""
    if op == "ping":
        out({"ok": True, "root": True})
    if op == "probe":
        out({"ok": True, **probe(arg)})
    if op == "create":
        out(create(arg))
    if op in ("status", "delete"):
        if not NAME.match(arg):
            raise RuntimeError("not a DiskWorks snapshot")
        s = next((x for x in mine() if x["name"] == arg), None)
        if op == "status":
            if not s:
                out({"ok": True, "exists": False, "valid": False})
            bad = len(s["attr"]) > 4 and s["attr"][4] in ("I", "S") or s["percent"].startswith("100")
            out({"ok": True, "exists": True, "valid": not bad, "percent": s["percent"]})
        if s:
            remove(s)
        out({"ok": True})
    if op == "sweep":
        n = 0
        for s in mine():
            try:
                remove(s)
                n += 1
            except Exception:
                pass
        out({"ok": True, "removed": n})
    raise RuntimeError("unknown request")


try:
    main()
except SystemExit:
    raise
except Exception as e:
    print(json.dumps({"ok": False, "error": str(e)}))
    sys.exit(1)
'''


def _run(cmd: list[str], timeout: float = 320) -> tuple[int, str, str]:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


# -- root (the helper, or a test) -------------------------------------------------------------------
def install(user: str) -> dict:
    """Runs as root, once: the tool and the sudoers entry for `user`."""
    if not IS_LINUX:
        raise RuntimeError("LVM snapshots are a Linux feature.")
    if not re.match(r"^[a-z_][a-z0-9_.-]{0,31}\$?$", user or "") or user == "root":
        raise RuntimeError("That user name cannot be used.")
    import shutil
    for tool in ("lvs", "lvcreate", "sudo", "findmnt", "lsblk"):
        if not (shutil.which(tool) or os.path.exists("/usr/sbin/" + tool) or os.path.exists("/sbin/" + tool)):
            raise RuntimeError(f"{tool} is not installed on this computer" + (" (LVM is not in use here)." if tool.startswith("lv") else "."))
    os.makedirs(os.path.dirname(TOOL), mode=0o755, exist_ok=True)
    tmp = TOOL + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(TOOL_SOURCE)
    os.chown(tmp, 0, 0)
    os.chmod(tmp, 0o755)
    os.replace(tmp, TOOL)
    stmp = SUDOERS + ".new"
    with open(stmp, "w", encoding="utf-8") as f:
        f.write(f"# Installed by DiskWorks: lets {user} make LVM snapshots for backups with this one tool.\n{user} ALL=(root) NOPASSWD: {TOOL}\n")
    os.chown(stmp, 0, 0)
    os.chmod(stmp, 0o440)
    visudo = shutil.which("visudo") or "/usr/sbin/visudo"
    code, out, err = _run([visudo, "-cf", stmp])
    if code != 0:
        os.remove(stmp)
        raise RuntimeError(f"The sudo rule was not accepted: {(err or out).strip()[:200]}")
    os.replace(stmp, SUDOERS)
    return {"ok": True, "tool": TOOL}


def uninstall() -> dict:
    if os.path.exists(TOOL):
        try:
            _run([TOOL, "sweep"])
        except (OSError, subprocess.TimeoutExpired):
            pass
    for p in (SUDOERS, TOOL):
        try:
            os.remove(p)
        except OSError:
            pass
    return {"ok": True}


def helper_verbs(helper) -> dict:
    return {"lvm_install": lambda rid, args: install(str(args.get("user") or "")),
            "lvm_remove": lambda rid, args: uninstall()}


# -- unprivileged (the app) -------------------------------------------------------------------------
_installed: tuple[float, bool] | None = None


def installed(fresh: bool = False) -> bool:
    """The tool exists and sudo lets this user run it without a password (cached for a minute).
    /etc/sudoers.d cannot be read by ordinary users, so sudo itself is asked."""
    global _installed
    import time
    if not IS_LINUX or not os.path.isfile(TOOL):
        return False
    if _installed and not fresh and time.time() - _installed[0] < 60:
        return _installed[1]
    try:
        ok = _run(["sudo", "-n", "-l", TOOL], 20)[0] == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    _installed = (time.time(), ok)
    return ok


def forget_cache() -> None:
    global _installed
    _installed = None


def request(op: str, arg: str = "", timeout: float = 320) -> dict:
    cmd = ["sudo", "-n", TOOL, op] + ([arg] if arg else [])
    try:
        code, out, err = _run(cmd, timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"the snapshot tool could not be run ({e})")
    try:
        r = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError("the snapshot tool was not allowed to run (" + ((err or out).strip().splitlines() or ["no answer"])[-1][:160] + ")")
    if not r.get("ok"):
        raise RuntimeError(str(r.get("error") or "the snapshot tool failed"))
    return r


def on_lvm(path: str) -> tuple[bool, str]:
    """Without root: is the path on an LVM volume? (whether there is room, only the tool can tell)"""
    try:
        code, out, _ = _run(["findmnt", "-n", "-o", "SOURCE,FSTYPE", "-T", path], 20)
        f = out.split()
        if code != 0 or len(f) < 2:
            return False, "its file system was not found"
        dev = f[0].split("[")[0]
        if not dev.startswith("/dev/"):
            return False, f"it is on {f[1]}, not on a disk volume"
        code, out, _ = _run(["lsblk", "-n", "-d", "-o", "TYPE", dev], 20)
        if out.strip() != "lvm":
            return False, f"it is not on an LVM volume (a plain {f[1]} partition has no snapshots)"
        return True, ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
