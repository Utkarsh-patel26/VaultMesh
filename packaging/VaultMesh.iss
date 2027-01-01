; Makes VaultMesh-Setup.exe. Called by scripts/package.py, which passes Version, Source and Out.
; It installs for the current user only, so Windows asks for no administrator, and updates can replace the program.
#ifndef Title
  #define Title "VaultMesh"
  #define Link "VaultMesh"
  #define Id "7C1B7C0E-5B1D-4F0B-9C43-6A0D5B0E27A1"
#endif

[Setup]
AppId={#Id}
AppName={#Title}
AppVersion={#Version}
AppPublisher=Utkarsh Patel
DefaultDirName={localappdata}\Programs\{#Title}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableProgramGroupPage=yes
DisableDirPage=auto
WizardStyle=modern
SetupIconFile={#Source}\_internal\vaultmesh\web\icon.ico
UninstallDisplayIcon={app}\VaultMesh.exe
UninstallDisplayName={#Title}
Compression=lzma2/max
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
OutputDir={#Out}
OutputBaseFilename={#Title}-Setup

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Source}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userprograms}\{#Link}"; Filename: "{app}\VaultMesh.exe"; Comment: "Opens the VaultMesh window"
Name: "{userdesktop}\{#Link}"; Filename: "{app}\VaultMesh.exe"; Comment: "Opens the VaultMesh window"

[Run]
Filename: "{app}\VaultMesh.exe"; Description: "Open it now"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\versions"
Type: filesandordirs; Name: "{app}\_internal"

[Code]
const RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

function Leave(): Boolean;
var Code: Integer;
begin
  Result := True;
  if FileExists(ExpandConstant('{app}\VaultMesh.exe')) then
    Result := Exec(ExpandConstant('{app}\VaultMesh.exe'), 'quit', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not Leave() then
    Result := 'VaultMesh is still running, perhaps because files are uploading. Quit it from its icon next to the clock, then try again.';
end;

function InitializeUninstall(): Boolean;
begin
  Result := Leave();
  if not Result then
    SuppressibleMsgBox('VaultMesh is still running, perhaps because files are uploading. Quit it from its icon next to the clock, then try again.', mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var Was: String;
begin
  { Only what belongs to this copy. The files on Telegram and the settings stay. }
  if (Step = usUninstall) and RegQueryStringValue(HKCU, RunKey, 'VaultMesh', Was)
    and (Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Was)) > 0) then
    RegDeleteValue(HKCU, RunKey, 'VaultMesh');
  if (Step = usUninstall) and RegQueryStringValue(HKCU, 'Software\Classes\*\shell\VaultMesh.Send\command', '', Was)
    and (Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Was)) > 0) then
    RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\*\shell\VaultMesh.Send');
end;
