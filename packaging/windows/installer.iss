; Inno Setup script for the HomeWatch Windows installer.
; Built by .github/workflows/windows.yml:  iscc /DAppVersion=x.y.z packaging\windows\installer.iss
; Installs for the current user only, so no administrator rights are needed.

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6B1E7F0A-3C52-4E8B-9A6D-5F2C1D8E4A71}
AppName=HomeWatch
AppVersion={#AppVersion}
AppPublisher=gruntoneer-maba
AppPublisherURL=https://github.com/gruntoneer-maba/HomeWatch
DefaultDirName={localappdata}\Programs\HomeWatch
DefaultGroupName=HomeWatch
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=HomeWatch-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\HomeWatch.exe
LicenseFile=..\..\LICENSE
CloseApplications=force

[Tasks]
Name: "startup"; Description: "Start HomeWatch when I sign in to Windows (recommended for CCTV)"
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
; dist\HomeWatch already holds the models and ffmpeg folders (copied in by the build workflow).
Source: "..\..\dist\HomeWatch\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\HomeWatch"; Filename: "{app}\HomeWatch.exe"
Name: "{group}\HomeWatch settings"; Filename: "{app}\HomeWatch.exe"; Parameters: "--settings"
Name: "{group}\HomeWatch recordings folder"; Filename: "{app}\HomeWatch.exe"; Parameters: "--folder"
Name: "{group}\Stop HomeWatch"; Filename: "{app}\HomeWatch.exe"; Parameters: "--stop"
Name: "{group}\Reset HomeWatch password"; Filename: "{app}\HomeWatch.exe"; Parameters: "--reset-password"
Name: "{group}\Uninstall HomeWatch"; Filename: "{uninstallexe}"
Name: "{userdesktop}\HomeWatch"; Filename: "{app}\HomeWatch.exe"; Tasks: desktopicon
Name: "{userstartup}\HomeWatch"; Filename: "{app}\HomeWatch.exe"; Parameters: "--no-browser"; Tasks: startup

[Run]
Filename: "{app}\HomeWatch.exe"; Description: "Start HomeWatch now"; Flags: nowait postinstall skipifsilent

[Code]
{ Ask a running HomeWatch to stop cleanly (it finishes its recordings) before files are replaced or removed. }
procedure StopHomeWatch(const ExePath: String);
var
  ResultCode: Integer;
begin
  if FileExists(ExePath) then
  begin
    Exec(ExePath, '--stop', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(4000);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopHomeWatch(ExpandConstant('{app}\HomeWatch.exe'));
  Result := '';
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    StopHomeWatch(ExpandConstant('{app}\HomeWatch.exe'));
end;

[Messages]
FinishedLabel=HomeWatch is installed. Your settings and recordings are kept in %LOCALAPPDATA%\HomeWatch, and uninstalling leaves them in place.
