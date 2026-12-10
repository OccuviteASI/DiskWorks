"""Windows: keep Explorer quiet while DiskWorks rewrites a drive (0.9.8).

When a drive's contents change, Windows AutoPlay looks at it: it opens an Explorer window, or asks
what to do with the drive. On a stick that has just been wiped or now holds something Windows cannot
read, that turns into "Please insert a disk into USB Drive (E:)" or "You need to format the disk".
DiskWorks switches AutoPlay off for this user while such a job runs and for half a minute after,
then puts the user's own settings back exactly as they were:

  HKCU\\...\\Explorer\\AutoplayHandlers\\DisableAutoplay = 1     (the switch in Settings > AutoPlay)
  HKCU\\...\\Policies\\Explorer\\NoDriveTypeAutoRun      = 0xFF  (all drive types)

The previous values are written to <state>/autoplay-saved.json BEFORE anything is changed, and the
file is removed after they are restored. If DiskWorks is killed in between, the next start finds the
file and restores them (recover()).
"""
from __future__ import annotations

import json
import os
import sys
import threading

IS_WIN = sys.platform == "win32"
VALUES = [
    (r"Software\Microsoft\Windows\CurrentVersion\Explorer\AutoplayHandlers", "DisableAutoplay", 1),
    (r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer", "NoDriveTypeAutoRun", 0xFF),
]
_lock = threading.Lock()
_holders = 0


def _file(sd: str) -> str:
    return os.path.join(sd, "autoplay-saved.json")


def _read(key: str, name: str):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            v, t = winreg.QueryValueEx(k, name)
            return int(v) if t == winreg.REG_DWORD else None
    except OSError:
        return None


def _write(key: str, name: str, value) -> None:
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
        if value is None:
            try:
                winreg.DeleteValue(k, name)
            except OSError:
                pass
        else:
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, int(value))


def _put_back(sd: str) -> None:
    f = _file(sd)
    try:
        with open(f, encoding="utf-8") as fh:
            saved = json.load(fh)
    except (OSError, ValueError):
        return
    for key, name, _ in VALUES:
        if name in saved:
            try:
                _write(key, name, saved[name])
            except OSError:
                pass
    try:
        os.remove(f)
    except OSError:
        pass


def suppress(sd: str) -> None:
    """A job that rewrites a drive starts. Never raises."""
    global _holders
    if not IS_WIN:
        return
    with _lock:
        _holders += 1
        if _holders > 1:
            return
        try:
            f = _file(sd)
            if not os.path.exists(f):                      # an unrestored file holds the true originals: keep it
                saved = {name: _read(key, name) for key, name, _ in VALUES}
                tmp = f + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(saved, fh)
                os.replace(tmp, f)
            for key, name, value in VALUES:
                _write(key, name, value)
        except Exception:
            pass


def release(sd: str, delay: float = 30.0) -> None:
    """The job ended. Windows still notices the new contents for a while, so wait before restoring."""
    if not IS_WIN:
        return

    def later():
        global _holders
        with _lock:
            _holders = max(0, _holders - 1)
            if _holders == 0:
                try:
                    _put_back(sd)
                except Exception:
                    pass
    if delay <= 0:
        later()
    else:
        t = threading.Timer(delay, later)
        t.daemon = True
        t.start()


def recover(sd: str) -> bool:
    """At start-up: settings a killed DiskWorks left switched off are put back. True when it did."""
    if not IS_WIN or not os.path.exists(_file(sd)):
        return False
    with _lock:
        if _holders:
            return False
        _put_back(sd)
    return True


def restore_now(sd: str) -> None:
    """DiskWorks is closing: put the settings back at once."""
    global _holders
    if not IS_WIN:
        return
    with _lock:
        _holders = 0
        try:
            _put_back(sd)
        except Exception:
            pass
