#define AppName "DLX Tray"
#define AppExe AppName + ".exe"
#define BundleDir "..\dist\" + AppName
#define AppVersion GetStringFileInfo(BundleDir + "\" + AppExe, "ProductVersion")

#if AppVersion == ""
  #error Run scripts/build.ps1 before compiling the installer.
#endif

[Setup]
AppId={{BCF71B3F-B7F7-4DF0-A121-9EC5CD3C6D5F}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
PrivilegesRequired=lowest
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
SetupIconFile=..\src\dlx_tray\resources\dlx-tray.ico
UninstallDisplayIcon={app}\{#AppExe}
OutputDir=Output
OutputBaseFilename=DLX-Tray-Setup-{#AppVersion}
VersionInfoVersion={#AppVersion}
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "ukrainian"; MessagesFile: "compiler:Languages\Ukrainian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Files]
Source: "{#BundleDir}\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\deeplx.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\DLX-LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#BundleDir}\_internal\*"; DestDir: "{app}\_internal"; Excludes: "\dlx_tray-*.dist-info"; Flags: ignoreversion recursesubdirs createallsubdirs
; Use one metadata directory so importlib reads the installed version after an upgrade.
Source: "{#BundleDir}\_internal\dlx_tray-{#AppVersion}.dist-info\*"; DestDir: "{app}\_internal\dlx_tray.dist-info"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{userprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent unchecked
; The app started this update and closed for it.
Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Flags: nowait; Check: IsUpdate

[CustomMessages]
english.CloseApp=Choose Exit from the DLX Tray notification area icon or File menu, then try uninstalling again.
ukrainian.CloseApp=Виберіть «Вийти» в меню іконки DLX Tray в області сповіщень або в меню «Файл» і повторіть спробу видалення.
english.StillRunning=The update was cancelled or DLX Tray did not close within a minute. Nothing was changed. Update again from the app.
ukrainian.StillRunning=Оновлення скасовано, або DLX Tray не закрилася за хвилину. Нічого не змінено. Повторіть оновлення з програми.
english.RemoveData=Also remove DLX Tray settings, translation history, and logs from %1?
ukrainian.RemoveData=Також видалити налаштування, історію перекладів і журнали DLX Tray з %1?
english.RemoveDataFailed=Some DLX Tray data could not be removed from %1.
ukrainian.RemoveDataFailed=Не вдалося повністю видалити дані DLX Tray з %1.

[Code]
const
  StartupKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  CSTR_EQUAL = 2;

function CompareStringOrdinal(Left: String; LeftCount: Integer; Right: String;
  RightCount, IgnoreCase: Integer): Integer;
  external 'CompareStringOrdinal@kernel32.dll stdcall';

procedure RemoveStartupEntry;
var
  Command: String;
begin
  if RegQueryStringValue(HKCU, StartupKey, '{#AppName}', Command) and
    (CompareStringOrdinal(Command, -1, '"' + ExpandConstant('{app}\{#AppExe}') +
      '" --autostart', -1, 1) = CSTR_EQUAL) then
    if not RegDeleteValue(HKCU, StartupKey, '{#AppName}') then
      Log('Could not remove the DLX Tray startup entry.');
end;

function CanRemoveExecutable(const FileName: String): Boolean;
var
  Stream: TFileStream;
begin
  Result := True;
  if not FileExists(FileName) then
    Exit;

  { Windows refuses a write handle while the executable image is loaded. }
  try
    Stream := TFileStream.Create(FileName, fmOpenWrite or fmShareDenyNone);
    Stream.Free;
  except
    Log(GetExceptionMessage);
    Result := False;
  end;
end;

{ DLX Tray passes the file that tells it that Setup works. }
function IsUpdate: Boolean;
begin
  Result := ExpandConstant('{param:UPDATE}') <> '';
end;

function InitializeSetup: Boolean;
begin
  { Without the report the app stays open, so an update must not go on. }
  Result := not IsUpdate or SaveStringToFile(ExpandConstant('{param:UPDATE}'), 'ready', False);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Attempts: Integer;
  Allowed: Boolean;
begin
  Result := '';
  if not IsUpdate then
    Exit;
  for Attempts := 1 to 300 do
  begin
    Allowed := FileExists(ExtractFilePath(ExpandConstant('{param:UPDATE}')) + 'go');
    if CanRemoveExecutable(ExpandConstant('{app}\{#AppExe}')) and
      CanRemoveExecutable(ExpandConstant('{app}\deeplx.exe')) then
    begin
      if Allowed then
        Exit;
      Break;
    end;
    { The answer comes at once, or the app has already given up on this Setup. }
    if (Attempts > 50) and not Allowed then
      Break;
    Sleep(200);
  end;
  Result := CustomMessage('StillRunning');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    if not (CanRemoveExecutable(ExpandConstant('{app}\{#AppExe}')) and
      CanRemoveExecutable(ExpandConstant('{app}\deeplx.exe'))) then
    begin
      SuppressibleMsgBox(CustomMessage('CloseApp'), mbError, MB_OK, IDOK);
      Abort;
    end;
    Exit;
  end;

  if CurUninstallStep <> usPostUninstall then
    Exit;

  RemoveStartupEntry;
  if UninstallSilent then
    Exit;

  DataDir := ExpandConstant('{userappdata}\{#AppName}');
  if DirExists(DataDir) and
    (MsgBox(FmtMessage(CustomMessage('RemoveData'), [DataDir]),
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES) then
  begin
    if not DelTree(DataDir, True, True, True) then
    begin
      Log('Could not remove all DLX Tray profile data.');
      MsgBox(FmtMessage(CustomMessage('RemoveDataFailed'), [DataDir]), mbError, MB_OK);
    end;
  end;
end;
