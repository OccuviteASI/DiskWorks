"""Start DiskWorks when the user signs in (0.6.0, R-102): the tray menu's and Settings'
"Start with Windows" / "Start at login".

DiskWorks starts with `--tray`: hidden in the tray, the window comes up from the icon (or at
once where there is no tray, e.g. macOS). Only the user's own sign-in is touched, never the
machine's, and only for a built DiskWorks (running from source has no stable program path).

  Windows  HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run, value "DiskWorks"
  Linux    ~/.config/autostart/diskworks.desktop  (XDG autostart: GNOME, KDE, Xfce, …)
  macOS    ~/Library/LaunchAgents/com.occuvite.diskworks.plist  (RunAtLoad)

The entry names the program's current path; the updater replaces the program in place, so the
path stays right across updates. If the program is moved, turning the option off and on again
writes the new path (and `status()` says when the entry points elsewhere).
"""
from __future__ import annotations

import os
import plistlib
import shlex
import sys

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
NAME = "DiskWorks"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
MAC_LABEL = "com.occuvite.diskworks"


def label() -> str:
    return "Start with Windows" if IS_WIN else "Start at login"


def program() -> list[str] | None:
    """The command that starts this DiskWorks; None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    exe = os.path.abspath(sys.executable)
    if IS_MAC:
        # inside DiskWorks.app/Contents/MacOS/: start the bundle's own executable
        return [exe, "--tray"]
    return [exe, "--tray"]


def _linux_file() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "autostart", "diskworks.desktop")


def _mac_file() -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/{MAC_LABEL}.plist")


def current() -> str | None:
    """The command the sign-in entry runs, or None when there is none."""
    try:
        if IS_WIN:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                val, _ = winreg.QueryValueEx(k, NAME)
                return str(val)
        if IS_MAC:
            with open(_mac_file(), "rb") as f:
                return " ".join(plistlib.load(f).get("ProgramArguments") or []) or None
        with open(_linux_file(), encoding="utf-8") as f:
            for line in f:
                if line.startswith("Exec="):
                    return line[5:].strip()
    except (OSError, ValueError):
        return None
    return None


def _command_text(cmd: list[str]) -> str:
    if IS_WIN:
        return " ".join(f'"{c}"' if (" " in c or not c.startswith("--")) else c for c in cmd)
    return " ".join(shlex.quote(c) for c in cmd)


def status() -> dict:
    cmd = program()
    cur = current()
    want = _command_text(cmd) if cmd else None
    return {"label": label(), "enabled": cur is not None, "available": cmd is not None,
            "stale": bool(cur and want and cur.strip() != want.strip() and not IS_MAC) or
                     bool(cur and cmd and IS_MAC and cmd[0] not in cur),
            "why": "" if cmd else "Only the built DiskWorks can start at sign-in (this one runs from source)."}


def set_enabled(on: bool) -> dict:
    cmd = program()
    if on and not cmd:
        raise RuntimeError("Only the built DiskWorks can start at sign-in (this one runs from source).")
    if IS_WIN:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            if on:
                winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, _command_text(cmd))
            else:
                try:
                    winreg.DeleteValue(k, NAME)
                except FileNotFoundError:
                    pass
    elif IS_MAC:
        path = _mac_file()
        if on:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                plistlib.dump({"Label": MAC_LABEL, "ProgramArguments": cmd, "RunAtLoad": True, "ProcessType": "Interactive"}, f)
        elif os.path.exists(path):
            os.remove(path)
    else:
        path = _linux_file()
        if on:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nType=Application\nName=DiskWorks\nComment=Disks, partitions and images\n"
                        f"Exec={_command_text(cmd)}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n")
        elif os.path.exists(path):
            os.remove(path)
    return status()
