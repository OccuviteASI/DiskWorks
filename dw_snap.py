"""Snapshot-consistent backups (0.9.5): one interface over Windows shadow copies (dw_vss.py) and
Linux LVM snapshots (dw_lvm.py). Everything else (a plain ext4 partition, FAT, exFAT, a network
share, macOS) is a plain copy; dw_backup then retries locked files and reports what it had to skip
or what changed while it was copied.

A snapshot here is {"kind": "vss"|"lvm", "id", "live": where the volume really is ("C:\\\\", "/home"),
"frozen": where its frozen copy is read, "warn"?}.
"""
from __future__ import annotations

import os
import re
import sys

IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
NAMES = {"vss": "VSS snapshot", "lvm": "LVM snapshot", "plain": "Plain copy (open files may be skipped)"}


def supported() -> bool:
    return IS_WIN or IS_LINUX


def installed(fresh: bool = False) -> bool:
    """The one-time approval has been given on this computer."""
    try:
        if IS_WIN:
            import dw_vss
            return dw_vss.installed(fresh)
        if IS_LINUX:
            import dw_lvm
            return dw_lvm.installed(fresh)
    except Exception:
        pass
    return False


def volume_of(path: str) -> str | None:
    """The volume a path is on, as the key snapshots are kept under: "C:\\\\" or the mount point."""
    if IS_WIN:
        return path[0].upper() + ":\\" if re.match(r"^[A-Za-z]:\\", path) else None
    p = os.path.realpath(path)
    while not os.path.ismount(p):
        q = os.path.dirname(p)
        if q == p:
            break
        p = q
    return p


def method(path: str, deep: bool = True) -> tuple[str, str]:
    """("vss" | "lvm" | "plain", why plain). Makes nothing. deep: also ask the root tool about free space."""
    if IS_WIN:
        import dw_vss
        if not re.match(r"^[A-Za-z]:\\", path):
            return "plain", "it is a network path (shadow copies exist on local drives only)"
        why = dw_vss.volume_why_not(path[0].upper() + ":\\")
        if why:
            return "plain", why
        if not dw_vss.installed():
            return "plain", "snapshots have not been approved on this computer yet"
        return "vss", ""
    if IS_LINUX:
        import dw_lvm
        ok, why = dw_lvm.on_lvm(path)
        if not ok:
            return "plain", why
        if not dw_lvm.installed():
            return "plain", "snapshots have not been approved on this computer yet"
        if deep:
            try:
                r = dw_lvm.request("probe", path, timeout=60)
            except RuntimeError as e:
                return "plain", str(e)
            if not r.get("lvm"):
                return "plain", str(r.get("why") or "no snapshot is possible there")
        return "lvm", ""
    return "plain", "this system has no snapshots DiskWorks can use"


def create(state_dir: str, path: str) -> dict:
    """Freeze the volume `path` is on. Raises RuntimeError with the reason when it cannot be done."""
    kind, why = method(path, deep=False)
    if kind == "plain":
        raise RuntimeError(why)
    if kind == "vss":
        import dw_vss
        root = path[0].upper() + ":\\"
        s = dw_vss.create(state_dir, root)
        return {"kind": "vss", "id": s["id"], "live": root, "frozen": s["device"] + "\\"}
    import dw_lvm
    r = dw_lvm.request("create", path)
    out = {"kind": "lvm", "id": str(r["id"]), "live": str(r["live"]), "frozen": str(r["frozen"])}
    if r.get("warn"):
        out["warn"] = str(r["warn"])
    return out


def still_good(state_dir: str, snap: dict) -> tuple[bool, str]:
    """A snapshot that ran out of room is dropped by the system; what was read from it afterwards is not a backup."""
    try:
        if snap["kind"] == "vss":
            import dw_vss
            return (True, "") if dw_vss.exists(state_dir, snap["id"]) else (False, "Windows removed the shadow copy (its storage ran out of room)")
        import dw_lvm
        r = dw_lvm.request("status", snap["id"], timeout=60)
        if not r.get("exists"):
            return False, "the snapshot is gone"
        if not r.get("valid"):
            return False, "the snapshot ran out of room (more changed on the volume during the backup than the volume group had free)"
        return True, ""
    except RuntimeError as e:
        return False, f"the snapshot could not be checked ({e})"


def delete(state_dir: str, snap: dict) -> None:
    if snap["kind"] == "vss":
        import dw_vss
        dw_vss.delete(state_dir, snap["id"])
    else:
        import dw_lvm
        dw_lvm.request("delete", snap["id"])


def sweep(state_dir: str) -> int:
    """Remove every snapshot DiskWorks made and did not remove (a crash, a power cut). Only when none is in use."""
    if not installed():
        return 0
    if IS_WIN:
        import dw_vss
        return dw_vss.sweep(state_dir)
    import dw_lvm
    return int(dw_lvm.request("sweep").get("removed") or 0)


def _under(path: str, root: str) -> str | None:
    """path relative to root ('' for root itself), or None when it is not inside."""
    sep = "\\" if IS_WIN else "/"
    a, b = (path.lower(), root.lower()) if IS_WIN else (path, root)
    b = b.rstrip(sep)
    if a.rstrip(sep) == b:
        return ""
    if a.startswith(b + sep):
        return path[len(b) + 1:]
    return None


def frozen_path(snap: dict, path: str) -> str:
    rel = _under(path, snap["live"])
    if rel is None:
        return path
    base = snap["frozen"]
    if not rel:
        return base
    return base + rel if base.endswith(("\\", "/")) else base + os.sep + rel


def live_path(snaps, path: str) -> str:
    for s in snaps:
        if not s:
            continue
        rel = _under(path, s["frozen"])
        if rel is not None:
            live = s["live"]
            if not rel:
                return live
            return live + rel if live.endswith(("\\", "/")) else live + os.sep + rel
    return path
