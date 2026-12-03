; DiskWorks for Windows: per-user installer (Inno Setup 6).  No administrator rights needed to
; install, update or uninstall: everything goes under %LOCALAPPDATA%\Programs\DiskWorks and the
; user's own registry.  DiskWorks itself still asks for administrator rights (Unlock) when a disk
; operation needs them.
;
; Built by build.py --installer (CI: .github/workflows/release.yml) from the one-folder build:
;   iscc /DAppVersion=<v> /DSrcDir=<dist\win64\DiskWorks> /DOutDir=<dist\win64> installer\DiskWorks.iss
;   -> DiskWorks-<v>-win64-setup.exe
;
; In-app updates run the new installer with
;   /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /UPDATE=1 /WAITPID=<pid>[,<pid>]
; which waits for the running DiskWorks (and its helper) to exit, replaces the files, leaves the
; user's choices alone (shortcuts, Start with Windows) and starts DiskWorks again.
; Settings, backup jobs and logs live in %LOCALAPPDATA%\DiskWorks and are kept on uninstall.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SrcDir
  #define SrcDir "..\dist\win64\DiskWorks"
#endif
#ifndef OutDir
  #define OutDir "..\dist\win64"
#endif

[Setup]
AppId={{7C4E2B1A-5D3F-4E8B-9A61-D15C0F4B2E77}
AppName=DiskWorks
AppVersion={#AppVersion}
AppVerName=DiskWorks {#AppVersion}
AppPublisher=Occuvite
AppPublisherURL=https://github.com/OccuviteASI/DiskWorks
AppSupportURL=https://github.com/OccuviteASI/DiskWorks/issues
AppUpdatesURL=https://github.com/OccuviteASI/DiskWorks/releases
VersionInfoVersion={#AppVersion}
VersionInfoProductName=DiskWorks
DefaultDirName={localappdata}\Programs\DiskWorks
DisableDirPage=auto
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutDir}
OutputBaseFilename=DiskWorks-{#AppVersion}-win64-setup
SetupIconFile=..\assets\diskworks.ico
UninstallDisplayIcon={app}\DiskWorks.exe
UninstallDisplayName=DiskWorks
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=force
RestartApplications=no
SetupLogging=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "autostart"; Description: "Start DiskWorks with Windows, in the tray (scheduled backups run while it is running)"
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[InstallDelete]
; the previous version's program files (never the user's data, which lives elsewhere)
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\DiskWorks"; Filename: "{app}\DiskWorks.exe"; Comment: "Disks, partitions, images and backups"
Name: "{autodesktop}\DiskWorks"; Filename: "{app}\DiskWorks.exe"; Tasks: desktopicon; Check: not IsUpdate

[Registry]
; the same entry DiskWorks writes itself (dw_autostart.py), so the tray menu's tick matches
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "DiskWorks"; \
  ValueData: """{app}\DiskWorks.exe"" --tray"; Tasks: autostart; Check: not IsUpdate

[Run]
Filename: "{app}\DiskWorks.exe"; Description: "Open DiskWorks now"; Flags: nowait postinstall skipifsilent
Filename: "{app}\DiskWorks.exe"; Parameters: "{code:RelaunchParams}"; Flags: nowait; Check: IsUpdate and not NoRelaunch

[Code]
const
  SYNCHRONIZE = $00100000;
  WAIT_TIMEOUT = $00000102;

function OpenProcess(dwDesiredAccess: DWORD; bInheritHandle: BOOL; dwProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(hHandle: THandle; dwMilliseconds: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

{ an automatic update (/TRAY=1) starts DiskWorks again hidden in the tray, where it was }
function RelaunchParams(Param: String): String;
begin
  if ExpandConstant('{param:TRAY|0}') = '1' then
    Result := '--tray'
  else
    Result := '';
end;

function NoRelaunch: Boolean;
begin
  Result := ExpandConstant('{param:NORELAUNCH|0}') = '1';
end;

{ Wait (up to 60 s each) for the DiskWorks processes that started this update to exit. }
procedure WaitForPids(List: String);
var
  Item: String;
  P: Integer;
  Pid: Integer;
  H: THandle;
begin
  while List <> '' do
  begin
    P := Pos(',', List);
    if P > 0 then
    begin
      Item := Copy(List, 1, P - 1);
      Delete(List, 1, P);
    end else
    begin
      Item := List;
      List := '';
    end;
    Pid := StrToIntDef(Trim(Item), 0);
    if Pid > 0 then
    begin
      H := OpenProcess(SYNCHRONIZE, False, Pid);
      if H <> 0 then
      begin
        Log(Format('Waiting for process %d to exit', [Pid]));
        if WaitForSingleObject(H, 60000) = WAIT_TIMEOUT then
          Log(Format('Process %d is still running after 60 s', [Pid]));
        CloseHandle(H);
      end;
    end;
  end;
end;

function InitializeSetup: Boolean;
var
  Pids: String;
begin
  Pids := ExpandConstant('{param:WAITPID|}');
  if Pids <> '' then
  begin
    WaitForPids(Pids);
    Sleep(1500);   { let Windows release the program files }
  end;
  Result := True;
end;

{ On uninstall, remove the Start with Windows entry when it points at this copy (DiskWorks may have
  written it itself from the tray menu, so the [Registry] flag alone does not cover it). }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Cmd: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'DiskWorks', Cmd) then
      if Pos(Lowercase(ExpandConstant('{app}')), Lowercase(Cmd)) > 0 then
        RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'DiskWorks');
  end;
end;
