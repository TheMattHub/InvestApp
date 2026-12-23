; The Windows installer, made by build.py. It installs for the current user, so Windows asks for no
; administrator password. Program: %LOCALAPPDATA%\Programs\InvestApp, replaced as a whole by an update.
; Records: %LOCALAPPDATA%\InvestApp, never touched except when the person says so while uninstalling.

[Setup]
; Never change the AppId: Windows recognises an update by it.
AppId={{D602EB38-5787-47CA-B73C-3CF51B2EC715}
AppName=InvestApp
AppVersion={#AppVersion}
AppVerName=InvestApp {#AppVersion}
AppPublisher=Matteo Brunetti
AppPublisherURL=https://github.com/TheMattHub/InvestApp
AppSupportURL=https://github.com/TheMattHub/InvestApp/issues
VersionInfoVersion={#AppVersion}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\InvestApp
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputBaseFilename=InvestApp-Setup
SetupIconFile=investapp.ico
UninstallDisplayIcon={app}\investapp.ico
WizardStyle=modern
WizardImageFile=wizard-side.bmp
WizardSmallImageFile=wizard-small.bmp
Compression=lzma2
SolidCompression=yes

[Messages]
WizardSelectTasks=Install InvestApp
SelectTasksDesc=It takes less than a minute and needs nothing else on this computer.
SelectTasksLabel2=Your records stay on this computer, in a folder of their own. Choose what you want, then click Install.
FinishedHeadingLabel=InvestApp is installed
FinishedLabel=Open it from the desktop or the Start menu. It shows in your web browser.

[Tasks]
Name: desktopicon; Description: "Put InvestApp on the desktop"
Name: autostart; Description: "Start InvestApp when I sign in to Windows, so that alerts and reminders arrive"; Flags: unchecked

[Dirs]
Name: "{localappdata}\InvestApp"; Flags: uninsneveruninstall

[InstallDelete]
; Files that a newer version no longer has must not stay behind.
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "investapp.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "investapp.cmd"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\InvestApp\InvestApp"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m investapp.windows_app open"; IconFilename: "{app}\investapp.ico"; Comment: "Open InvestApp in the browser"
Name: "{userprograms}\InvestApp\Stop InvestApp"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m investapp.windows_app stop"; IconFilename: "{app}\investapp.ico"
Name: "{userprograms}\InvestApp\InvestApp records folder"; Filename: "{localappdata}\InvestApp"
Name: "{userdesktop}\InvestApp"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m investapp.windows_app open"; IconFilename: "{app}\investapp.ico"; Tasks: desktopicon
Name: "{userstartup}\InvestApp"; Filename: "{app}\python\pythonw.exe"; Parameters: "-m investapp.windows_app start"; IconFilename: "{app}\investapp.ico"; Tasks: autostart

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "-m investapp.windows_app open"; Description: "Open InvestApp"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\app"

[Code]
procedure CurPageChanged(Page: Integer);
begin
  if Page = wpSelectTasks then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonInstall);
end;

function RunApp(Command: String): Boolean;
var
  Code: Integer;
begin
  Result := Exec(ExpandConstant('{app}\python\pythonw.exe'), '-m investapp.windows_app ' + Command,
                 '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

{ An update: stop the running copy and save the records before anything is replaced. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not FileExists(ExpandConstant('{app}\python\pythonw.exe')) then
    exit;
  RunApp('release');
  if not RunApp('backup') then
    if SuppressibleMsgBox('A copy of your records could not be saved before the update.' + #13#10#13#10 +
        'Update anyway?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) <> IDYES then
      Result := 'The update was stopped. Nothing was changed.';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then
    RunApp('release');
  if Step = usPostUninstall then
    if SuppressibleMsgBox('InvestApp is removed.' + #13#10#13#10 + 'Delete your records too: profile, holdings, ' +
        'trades, settings and backups? This cannot be undone.' + #13#10#13#10 +
        'Choose No to keep them for a later install.', mbConfirmation,
        MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DelTree(ExpandConstant('{localappdata}\InvestApp'), True, True, True);
end;
