"""Windows shadow copies for backups (0.9.5): a frozen view of a drive, so files another program
holds open are backed up too.

Only an administrator may create a shadow copy, and scheduled backups run without those rights.
So, after ONE approval, a small agent is installed that Windows runs elevated on request:

  %ProgramFiles%\\DiskWorks\\vss-agent.ps1   the agent: a short PowerShell script only administrators can change
  scheduled task "DiskWorks VSS"            runs it with the highest privileges, on demand, for this user
  <state dir>\\vss-request.json             what DiskWorks asks (written by the unprivileged app)
  %ProgramData%\\DiskWorks\\vss\\<nonce>.json  the agent's answer (only administrators can write there)
  HKLM\\SOFTWARE\\DiskWorks\\Vss              the shadow copies the agent made (only those can it delete)

The agent can create a shadow copy of a drive letter, delete or check one it made itself (or delete
all of those), and say that it works. Nothing in a request is ever executed. It is deliberately not the
DiskWorks program: the per-user install folder is writable without administrator rights, and
whatever a task runs elevated must not be.

Shadow copies are made with Win32_ShadowCopy (context ClientAccessible): the drive as it was at
one instant, the state it would have after a power cut. Applications are not asked to flush first.
The app reads the copy unprivileged as \\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopyN\\...;
file permissions apply there as on the live drive.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time

IS_WIN = sys.platform == "win32"
TASK = "DiskWorks VSS"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0
_lock = threading.Lock()
_installed: tuple[float, bool] | None = None

AGENT = r'''# DiskWorks shadow-copy agent. Installed by DiskWorks (Backup > Include files that are in use).
# Runs elevated from the scheduled task "DiskWorks VSS". It creates a shadow copy of a drive,
# deletes or checks one it created itself (or all of those), or answers a ping; nothing else, and
# nothing from a request is run.
$ErrorActionPreference = 'Stop'
$req = '__REQUEST__'
$out = Join-Path $env:ProgramData 'DiskWorks\vss'
$key = 'HKLM:\SOFTWARE\DiskWorks\Vss'
function Answer($nonce, $obj) {
  $tmp = Join-Path $out ($nonce + '.tmp')
  $obj | ConvertTo-Json -Compress | Set-Content -LiteralPath $tmp -Encoding UTF8
  Move-Item -LiteralPath $tmp -Destination (Join-Path $out ($nonce + '.json')) -Force
}
function Mine() { if (Test-Path $key) { @((Get-Item $key).Property) } else { @() } }
$nonce = ''
try {
  if (-not (Test-Path $key)) { New-Item -Path $key -Force | Out-Null }
  if (-not (Test-Path $out)) { throw 'The answer folder is missing; switch the option off and on again in DiskWorks.' }
  # tidy up: answers older than an hour, and our shadow copies older than three days (a backup that never finished)
  Get-ChildItem -LiteralPath $out -File | Where-Object { $_.LastWriteTime -lt (Get-Date).AddHours(-1) } | Remove-Item -Force -ErrorAction SilentlyContinue
  $old = (Get-Date).AddDays(-3).ToFileTimeUtc()
  foreach ($id in (Mine)) {
    $made = [int64]0
    [void][int64]::TryParse([string](Get-ItemProperty -Path $key -Name $id).$id, [ref]$made)
    if ($made -lt $old) {
      Get-CimInstance Win32_ShadowCopy | Where-Object { $_.ID -eq $id } | Remove-CimInstance -ErrorAction SilentlyContinue
      Remove-ItemProperty -Path $key -Name $id -ErrorAction SilentlyContinue
    }
  }
  $r = Get-Content -LiteralPath $req -Raw | ConvertFrom-Json
  $nonce = [string]$r.nonce
  if ($nonce -notmatch '^[0-9a-f]{32}$') { exit 2 }
  if (Test-Path -LiteralPath (Join-Path $out ($nonce + '.json'))) { exit 0 }
  $op = [string]$r.op
  if ($op -eq 'ping') {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    Answer $nonce @{ ok = $true; admin = [bool]$admin }
  } elseif ($op -eq 'create') {
    $vol = [string]$r.volume
    if ($vol -notmatch '^[A-Za-z]:\\$') { throw 'Not a drive letter.' }
    if (@(Mine).Count -ge 8) { throw 'Too many DiskWorks shadow copies exist already.' }
    $c = Invoke-CimMethod -ClassName Win32_ShadowCopy -MethodName Create -Arguments @{ Volume = $vol; Context = 'ClientAccessible' }
    if ($c.ReturnValue -ne 0) { throw ('Windows could not create the shadow copy (code ' + $c.ReturnValue + ').') }
    $id = [string]$c.ShadowID
    New-ItemProperty -Path $key -Name $id -Value ([string](Get-Date).ToFileTimeUtc()) -PropertyType String -Force | Out-Null
    $s = Get-CimInstance Win32_ShadowCopy | Where-Object { $_.ID -eq $id }
    if (-not $s) { throw 'The shadow copy was created but cannot be found.' }
    Answer $nonce @{ ok = $true; id = $id; device = [string]$s.DeviceObject }
  } elseif ($op -eq 'delete') {
    $id = [string]$r.id
    if (@(Mine) -notcontains $id) { throw 'Not a shadow copy DiskWorks made.' }
    Get-CimInstance Win32_ShadowCopy | Where-Object { $_.ID -eq $id } | Remove-CimInstance
    Remove-ItemProperty -Path $key -Name $id
    Answer $nonce @{ ok = $true }
  } elseif ($op -eq 'check') {
    $id = [string]$r.id
    if (@(Mine) -notcontains $id) { throw 'Not a shadow copy DiskWorks made.' }
    $s = Get-CimInstance Win32_ShadowCopy | Where-Object { $_.ID -eq $id }
    Answer $nonce @{ ok = $true; exists = [bool]$s }
  } elseif ($op -eq 'sweep') {
    $n = 0
    foreach ($id in (Mine)) {
      Get-CimInstance Win32_ShadowCopy | Where-Object { $_.ID -eq $id } | Remove-CimInstance -ErrorAction SilentlyContinue
      Remove-ItemProperty -Path $key -Name $id -ErrorAction SilentlyContinue
      $n++
    }
    Answer $nonce @{ ok = $true; removed = $n }
  } else { throw 'Unknown request.' }
} catch {
  if ($nonce -match '^[0-9a-f]{32}$') { try { Answer $nonce @{ ok = $false; error = [string]$_.Exception.Message } } catch {} }
  exit 1
}
'''

TASK_XML = '''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Lets DiskWorks freeze a drive (shadow copy) for a backup, so files in use are included. Installed from DiskWorks; remove it there (Backup, edit a backup, untick "Include files that are in use").</Description>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>__SID__</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>Queue</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT15M</ExecutionTimeLimit>
    <Priority>6</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>__POWERSHELL__</Command>
      <Arguments>-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "__SCRIPT__"</Arguments>
    </Exec>
  </Actions>
</Task>
'''


def _run(cmd: list[str], timeout: float = 60) -> tuple[int, str]:
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW)
    return r.returncode, ((r.stdout or b"") + (r.stderr or b"")).decode("mbcs" if IS_WIN else "utf-8", "replace").strip()


def script_path() -> str:
    return os.path.join(os.environ.get("ProgramFiles") or r"C:\Program Files", "DiskWorks", "vss-agent.ps1")


def answer_dir() -> str:
    return os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "DiskWorks", "vss")


def request_path(state_dir: str) -> str:
    return os.path.join(state_dir, "vss-request.json")


def _xml(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def agent_script(state_dir: str) -> str:
    return AGENT.replace("__REQUEST__", request_path(state_dir).replace("'", "''"))


def task_xml(sid: str) -> str:
    ps = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return TASK_XML.replace("__SID__", _xml(sid)).replace("__POWERSHELL__", _xml(ps)).replace("__SCRIPT__", _xml(script_path()))


# -- elevated (the helper) --------------------------------------------------------------------------
def install(state_dir: str, user: str) -> dict:
    """Runs elevated, once: the agent script, the answer folder, the task. `user` is DOMAIN\\name of
    whoever runs DiskWorks; the approval must have been given as that same account."""
    if not IS_WIN:
        raise RuntimeError("Shadow copies are a Windows feature.")
    code, out = _run(["whoami", "/user", "/fo", "csv", "/nh"])
    m = re.search(r'"([^"]+)","(S-[0-9-]+)"', out)
    if code != 0 or not m:
        raise RuntimeError(f"Could not read the account ({out[:120]}).")
    me, sid = m.group(1), m.group(2)
    if user and me.lower() != user.lower():
        raise RuntimeError(f"The approval was given as {me}, but DiskWorks runs as {user}. Including files in use needs "
                           "DiskWorks to run under an account that is an administrator itself.")
    if not os.path.isabs(state_dir) or not os.path.isdir(state_dir):
        raise RuntimeError("DiskWorks' settings folder was not found.")
    sp = script_path()
    os.makedirs(os.path.dirname(sp), exist_ok=True)
    with open(sp, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(agent_script(state_dir))
    ad = answer_dir()
    os.makedirs(ad, exist_ok=True)
    # administrators and SYSTEM write; everyone else only reads the answers
    code, out = _run(["icacls", ad, "/inheritance:r", "/grant:r", "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX"])
    if code != 0:
        raise RuntimeError(f"Could not protect {ad}: {out[:200]}")
    xml = os.path.join(ad, "task.xml")
    with open(xml, "w", encoding="utf-16") as f:
        f.write(task_xml(sid))
    try:
        code, out = _run(["schtasks", "/create", "/tn", TASK, "/xml", xml, "/f"])
    finally:
        try:
            os.remove(xml)
        except OSError:
            pass
    if code != 0:
        raise RuntimeError(f"Windows did not accept the task: {out[:300]}")
    return {"ok": True, "script": sp, "task": TASK}


def uninstall() -> dict:
    """Runs elevated: the task, the script, and any shadow copies the agent still holds."""
    if not IS_WIN:
        return {"ok": True}
    _run(["schtasks", "/delete", "/tn", TASK, "/f"])
    ps = ("$k='HKLM:\\SOFTWARE\\DiskWorks\\Vss'; if (Test-Path $k) { foreach ($id in @((Get-Item $k).Property)) { "
          "Get-CimInstance Win32_ShadowCopy | Where-Object { $_.ID -eq $id } | Remove-CimInstance -ErrorAction SilentlyContinue }; Remove-Item $k -Force }")
    try:
        _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        pass
    for p in (script_path(),):
        try:
            os.remove(p)
        except OSError:
            pass
    return {"ok": True}


def helper_verbs(helper) -> dict:
    return {"vss_install": lambda rid, args: install(str(args.get("stateDir") or ""), str(args.get("user") or "")),
            "vss_remove": lambda rid, args: uninstall()}


# -- unprivileged (the app) -------------------------------------------------------------------------
def installed(fresh: bool = False) -> bool:
    """The agent script and its task exist (cached for a minute)."""
    global _installed
    if not IS_WIN:
        return False
    if _installed and not fresh and time.time() - _installed[0] < 60:
        return _installed[1]
    ok = os.path.isfile(script_path())
    if ok:
        try:
            ok = _run(["schtasks", "/query", "/tn", TASK], timeout=30)[0] == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
    _installed = (time.time(), ok)
    return ok


def forget_cache() -> None:
    global _installed
    _installed = None


def request(state_dir: str, op: str, timeout: float = 180, **kw) -> dict:
    """Ask the agent; one request at a time. Raises RuntimeError with the agent's reason."""
    with _lock:
        nonce = secrets.token_hex(16)
        rp = request_path(state_dir)
        tmp = rp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"op": op, "nonce": nonce, **kw}, f)
        os.replace(tmp, rp)
        if os.environ.get("DISKWORKS_VSS_DIRECT"):
            # tests on a machine where this process is an administrator already: the agent itself, without the task
            _run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script_path()], timeout=timeout)
            code, out = 0, ""
        else:
            code, out = _run(["schtasks", "/run", "/tn", TASK], timeout=60)
        if code != 0:
            forget_cache()
            raise RuntimeError(f"Windows did not start the shadow-copy task ({out[:160]})")
        ans = os.path.join(answer_dir(), nonce + ".json")
        t0 = time.time()
        while time.time() - t0 < timeout:
            if os.path.exists(ans):
                try:
                    with open(ans, encoding="utf-8-sig") as f:
                        r = json.load(f)
                except (OSError, ValueError):
                    time.sleep(0.2)
                    continue
                if not r.get("ok"):
                    raise RuntimeError(str(r.get("error") or "the shadow-copy task failed"))
                return r
            time.sleep(0.25)
        raise RuntimeError("the shadow-copy task did not answer (it needs an account that is an administrator)")


def create(state_dir: str, volume: str) -> dict:
    """{"id", "device", "root"}: root is where the frozen drive's top folder is read."""
    r = request(state_dir, "create", volume=volume)
    dev = str(r.get("device") or "")
    if not re.match(r"^\\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy\d+$", dev):
        raise RuntimeError("the shadow copy has an unexpected address")
    return {"id": str(r["id"]), "device": dev, "volume": volume}


def delete(state_dir: str, shadow_id: str) -> None:
    request(state_dir, "delete", id=shadow_id)


def exists(state_dir: str, shadow_id: str) -> bool:
    return bool(request(state_dir, "check", id=shadow_id).get("exists"))


def sweep(state_dir: str) -> int:
    """Delete every shadow copy the agent still holds (at start-up: none can be in use)."""
    return int(request(state_dir, "sweep").get("removed") or 0)


def volume_why_not(root: str) -> str | None:
    """Why a drive cannot be frozen (None when it can): only local NTFS / ReFS drives have shadow copies."""
    if not IS_WIN:
        return "shadow copies are a Windows feature"
    import ctypes
    k = ctypes.windll.kernel32
    kind = k.GetDriveTypeW(ctypes.c_wchar_p(root))
    if kind == 4:
        return "it is a network drive (shadow copies exist on local drives only)"
    if kind not in (2, 3):
        return "it is not a local disk"
    fs = ctypes.create_unicode_buffer(64)
    if not k.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, None, None, None, fs, 64):
        return "its file system could not be read"
    if fs.value.upper() not in ("NTFS", "REFS"):
        return f"its file system is {fs.value or 'unknown'} (shadow copies need NTFS)"
    return None


def frozen_path(shadow: dict, path: str) -> str:
    """C:\\Users\\me\\file -> \\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy7\\Users\\me\\file"""
    return shadow["device"] + "\\" + path[3:]


def live_path(shadows, path: str) -> str:
    """The reverse, for messages and comparisons."""
    for s in shadows:
        if s and path.startswith(s["device"]):
            return s["volume"] + path[len(s["device"]):].lstrip("\\")
    return path
