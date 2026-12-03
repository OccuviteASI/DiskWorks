"""A native alert that stays until it is answered (0.8.4: a failed backup).

  Windows  MessageBoxW, system-modal, warning icon, Yes / No ("open DiskWorks?")
  macOS    osascript `display alert ... as critical` with Later / Open DiskWorks
  Linux    zenity --question, else kdialog --warningyesno, else notify-send --urgency=critical

Runs on its own thread, so the caller never waits for the user. `on_open` is called when the
user chooses to open DiskWorks.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"


def alert(title: str, message: str, on_open=None) -> None:
    threading.Thread(target=_alert, args=(title, message, on_open), daemon=True, name="alert").start()


def _alert(title: str, message: str, on_open) -> None:
    try:
        if _show(title, message) and on_open:
            on_open()
    except Exception:
        pass


def _show(title: str, message: str) -> bool:
    """True when the user asked to open DiskWorks."""
    question = message + "\n\nOpen DiskWorks to see the details?"
    if IS_WIN:
        import ctypes
        MB_YESNO, MB_ICONWARNING, MB_SYSTEMMODAL, MB_SETFOREGROUND, MB_TOPMOST = 0x4, 0x30, 0x1000, 0x10000, 0x40000
        r = ctypes.windll.user32.MessageBoxW(None, question, title, MB_YESNO | MB_ICONWARNING | MB_SYSTEMMODAL | MB_SETFOREGROUND | MB_TOPMOST)
        return r == 6                     # IDYES
    if IS_MAC:
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        script = (f'display alert "{esc(title)}" message "{esc(message)}" as critical '
                  'buttons {"Later", "Open DiskWorks"} default button "Open DiskWorks"')
        r = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True)
        return "Open DiskWorks" in (r.stdout or "")
    if shutil.which("zenity"):
        r = subprocess.run(["zenity", "--question", "--icon-name=dialog-warning", f"--title={title}", f"--text={question}",
                            "--ok-label=Open DiskWorks", "--cancel-label=Later", "--width=420"], capture_output=True)
        return r.returncode == 0
    if shutil.which("kdialog"):
        r = subprocess.run(["kdialog", "--title", title, "--warningyesno", question, "--yes-label", "Open DiskWorks",
                            "--no-label", "Later"], capture_output=True)
        return r.returncode == 0
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "--urgency=critical", "--app-name=DiskWorks", title, message], capture_output=True)
    return False
