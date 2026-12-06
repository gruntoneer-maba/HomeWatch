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
SetupIconFile=HomeWatch.ico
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
Name: "{group}\Stop HomeWatch"; Filename: "{app}\HomeWatch.exe"; Parameters: "--stop"; Comment: "Close HomeWatch (cameras stop recording). Windows keeps running."
Name: "{group}\Reset HomeWatch password"; Filename: "{app}\HomeWatch.exe"; Parameters: "--reset-password"
Name: "{group}\Uninstall HomeWatch"; Filename: "{uninstallexe}"
Name: "{userdesktop}\HomeWatch"; Filename: "{app}\HomeWatch.exe"; Tasks: desktopicon
Name: "{userdesktop}\Shut down HomeWatch"; Filename: "{app}\HomeWatch.exe"; Parameters: "--stop"; Comment: "Close HomeWatch (cameras stop recording). Windows keeps running."; Tasks: desktopicon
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
    { --wait returns once HomeWatch has saved its recordings and closed (at most 90 s) }
    Exec(ExePath, '--stop --wait', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(1000);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopHomeWatch(ExpandConstant('{app}\HomeWatch.exe'));
  Result := '';
end;

var
  MediaFolders: TArrayOfString;
  DeleteMedia: Boolean;
  KeepSettings: Boolean;

{ Ask HomeWatch which data and recordings folders it uses (it reads config.yaml and leaves out
  anything unsafe to delete whole, such as a drive root or a standard Windows folder).
  Each line of the answer is "folder|size". }
procedure ReadMediaFolders;
var
  InfoFile, Line: String;
  Lines: TArrayOfString;
  I, N, ResultCode: Integer;
begin
  SetArrayLength(MediaFolders, 0);
  InfoFile := ExpandConstant('{tmp}\homewatch-folders.txt');
  if not FileExists(ExpandConstant('{app}\HomeWatch.exe')) then
    Exit;
  if not Exec(ExpandConstant('{app}\HomeWatch.exe'), '--uninstall-info "' + InfoFile + '"', '',
              SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Exit;
  if not LoadStringsFromFile(InfoFile, Lines) then
    Exit;
  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    Line := Trim(Lines[I]);
    { drop a UTF-8 byte-order mark, whichever way it was read }
    if (Length(Line) > 0) and (Line[1] = #$FEFF) then
      Delete(Line, 1, 1);
    if Copy(Line, 1, 3) = #$EF#$BB#$BF then
      Delete(Line, 1, 3);
    if Pos('|', Line) > 1 then
    begin
      N := GetArrayLength(MediaFolders);
      SetArrayLength(MediaFolders, N + 1);
      MediaFolders[N] := Line;
    end;
  end;
end;

function FolderOf(const Entry: String): String;
begin
  Result := Copy(Entry, 1, Pos('|', Entry) - 1);
end;

function SizeText(const Entry: String): String;
begin
  Result := Copy(Entry, Pos('|', Entry) + 1, Length(Entry));
end;

procedure AskAboutMedia;
var
  Msg: String;
  I: Integer;
begin
  DeleteMedia := False;
  if GetArrayLength(MediaFolders) = 0 then
    Exit;
  Msg := 'Do you also want to delete your HomeWatch recordings, event pictures and saved faces?' + #13#10#13#10;
  for I := 0 to GetArrayLength(MediaFolders) - 1 do
    Msg := Msg + '    ' + FolderOf(MediaFolders[I]) + '   (' + SizeText(MediaFolders[I]) + ')' + #13#10;
  Msg := Msg + #13#10 + 'Yes deletes these folders and everything in them. This can''t be undone.' + #13#10 +
         'No keeps them, so you can copy or delete them yourself later.';
  { silent uninstalls keep the recordings }
  DeleteMedia := SuppressibleMsgBox(Msg, mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
end;

procedure AskAboutSettings;
begin
  KeepSettings := False;
  if not FileExists(ExpandConstant('{localappdata}\HomeWatch\config.yaml')) then
    Exit;
  { silent uninstalls remove the settings }
  KeepSettings := SuppressibleMsgBox(
    'Keep your HomeWatch settings?' + #13#10#13#10 +
    'They hold your cameras, sign-in, Home Assistant connection and other choices, so a later install ' +
    'can carry on where you left off.' + #13#10#13#10 +
    'Yes keeps them. No deletes them.', mbConfirmation, MB_YESNO or MB_DEFBUTTON1, IDNO) = IDYES;
end;

{ Settings: config.yaml, its backup and the logs. }
procedure RemoveSettings(const Root: String);
var
  I: Integer;
begin
  DeleteFile(Root + '\config.yaml');
  DeleteFile(Root + '\config.yaml.bak');
  DeleteFile(Root + '\config.yaml.tmp');
  DeleteFile(Root + '\config.check.yaml');
  DeleteFile(Root + '\homewatch.log');
  for I := 1 to 9 do
    DeleteFile(Root + '\homewatch.log.' + IntToStr(I));
  DeleteFile(Root + '\stop.request');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Root: String;
  I: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    ReadMediaFolders;
    StopHomeWatch(ExpandConstant('{app}\HomeWatch.exe'));
    AskAboutSettings;
    AskAboutMedia;
  end;
  if CurUninstallStep = usPostUninstall then
  begin
    Root := ExpandConstant('{localappdata}\HomeWatch');
    if not KeepSettings then
      RemoveSettings(Root);
    if DeleteMedia then
      for I := 0 to GetArrayLength(MediaFolders) - 1 do
        DelTree(FolderOf(MediaFolders[I]), True, True, True);
    RemoveDir(Root);  { only goes if nothing is left in it }
  end;
end;

[Messages]
FinishedLabel=HomeWatch is installed. Your settings and recordings are kept in %LOCALAPPDATA%\HomeWatch. Uninstalling asks whether to keep the settings and recordings.
