# Windows installer test (CI): install silently, start the installed DiskWorks, update it while it
# runs (the in-app update's command line), check it restarts and keeps the user's choices, then
# uninstall.  Usage:  pwsh tools/installer_test.ps1 -Setup dist\win64\DiskWorks-<v>-win64-setup.exe -Version <v>
param([Parameter(Mandatory)] [string] $Setup, [Parameter(Mandatory)] [string] $Version)
$ErrorActionPreference = 'Stop'
$app = Join-Path $env:LOCALAPPDATA 'Programs\DiskWorks'
$exe = Join-Path $app 'DiskWorks.exe'
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$menu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\DiskWorks.lnk'
$fails = @()
function Check($cond, $what) { if ($cond) { "ok   $what" } else { "FAIL $what"; $script:fails += $what } }
function RunValue { (Get-ItemProperty -Path $runKey -Name DiskWorks -ErrorAction SilentlyContinue).DiskWorks }
function WaitStatus($port) {
  for ($i = 0; $i -lt 120; $i++) { Start-Sleep -Milliseconds 500; try { return Invoke-RestMethod "http://127.0.0.1:$port/api/status" } catch {} }
  return $null
}
function InstalledProcs { @(Get-Process DiskWorks -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($app, 'OrdinalIgnoreCase') }) }

Remove-ItemProperty -Path $runKey -Name DiskWorks -ErrorAction SilentlyContinue

"== install (per user, Start with Windows ticked)"
$p = Start-Process $Setup -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/TASKS=autostart', "/LOG=$PWD\install.log" -PassThru -Wait
Check ($p.ExitCode -eq 0) "installer exit code 0 ($($p.ExitCode))"
Check (Test-Path $exe) "DiskWorks.exe in $app"
Check (Test-Path (Join-Path $app 'unins000.exe')) "uninstaller present"
Check (Test-Path (Join-Path $app '_internal')) "program files (_internal) present"
Check (Test-Path $menu) "Start menu shortcut"
Check ((RunValue) -eq "`"$exe`" --tray") "Start with Windows entry = `"$exe`" --tray  (got: $(RunValue))"

"== start the installed copy"
$d = Start-Process $exe -ArgumentList '--no-open', '--port', '8797' -PassThru
$s = WaitStatus 8797
Check ($null -ne $s) "the installed DiskWorks answers"
if ($s) {
  Check ($s.version -eq $Version -and $s.frozen) "version $($s.version), frozen $($s.frozen)"
  $u = Invoke-RestMethod http://127.0.0.1:8797/api/update
  Check ($u.installed -eq $true -and $u.canInstallApp -eq $false) "knows it is installed (installed=$($u.installed))"
  Check ($u.autostart.enabled -eq $true -and -not $u.autostart.stale) "Start with Windows shows as on, for this copy"
}

"== update while it runs (the in-app updater's command line)"
Remove-ItemProperty -Path $runKey -Name DiskWorks -ErrorAction SilentlyContinue      # the user switched it off
$up = Start-Process $Setup -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/UPDATE=1', "/WAITPID=$($d.Id)", '/TRAY=1', "/LOG=$PWD\update.log" -PassThru
Start-Sleep 4
Check (-not $up.HasExited) "the installer waits for the running DiskWorks"
try { Invoke-RestMethod -Method Post http://127.0.0.1:8797/api/quit -Body '{}' | Out-Null } catch {}
if (-not $up.WaitForExit(180000)) { Check $false "update finished within 3 minutes"; Stop-Process -Id $up.Id -Force }
else { Check ($up.ExitCode -eq 0) "update exit code 0 ($($up.ExitCode))" }
Check ($null -eq (RunValue)) "update left Start with Windows off (as the user set it)"
Start-Sleep 5
$re = InstalledProcs
Check ($re.Count -ge 1) "DiskWorks started again after the update"
$cmd = (Get-CimInstance Win32_Process -Filter "ProcessId = $($re[0].Id)" -ErrorAction SilentlyContinue).CommandLine
Check ("$cmd" -match '--tray') "an automatic update (/TRAY=1) restarts it in the tray  ($cmd)"
$re | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep 2

"== uninstall"
Set-ItemProperty -Path $runKey -Name DiskWorks -Value "`"$exe`" --tray"     # as the tray menu writes it
$un = Start-Process (Join-Path $app 'unins000.exe') -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART' -PassThru -Wait
for ($i = 0; $i -lt 60 -and (Test-Path $exe); $i++) { Start-Sleep 1 }    # the uninstaller finishes from a temp copy
Start-Sleep 2
Check (-not (Test-Path $exe)) "program removed"
Check (-not (Test-Path $menu)) "Start menu shortcut removed"
Check ($null -eq (RunValue)) "Start with Windows entry removed"
Check (Test-Path (Join-Path $env:LOCALAPPDATA 'DiskWorks')) "settings folder kept"

if ($fails.Count) { "FAILED: $($fails -join '; ')"; exit 1 }
"all installer checks passed"
