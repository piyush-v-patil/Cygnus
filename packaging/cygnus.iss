; CygnusSetup.exe: for this user only, so no administrator prompt.
#ifndef Version
  #error Pass /DVersion=x.y.z
#endif
[Setup]
AppId={{6E0A3C52-3B0E-4B52-9E57-0C1B6B7E9A11}
AppName=Cygnus
AppVersion={#Version}
AppPublisher=Cygnus
DefaultDirName={localappdata}\Programs\Cygnus
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=CygnusSetup
SetupIconFile=..\dist\Cygnus\cygnus.ico
UninstallDisplayIcon={app}\cygnus.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Files]
Source: "..\dist\Cygnus\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

; before 0.4.1 the icons started a program of our own, which antivirus programs blocked
[InstallDelete]
Type: files; Name: "{app}\Cygnus.exe"

[Icons]
Name: "{autoprograms}\Cygnus"; Filename: "{app}\start\pythonw.exe"; Parameters: """{app}\start\cygnus.py"""; WorkingDir: "{app}"; IconFilename: "{app}\cygnus.ico"; Comment: "Cygnus"
Name: "{autodesktop}\Cygnus"; Filename: "{app}\start\pythonw.exe"; Parameters: """{app}\start\cygnus.py"""; WorkingDir: "{app}"; IconFilename: "{app}\cygnus.ico"; Comment: "Cygnus"

[Run]
Filename: "{app}\start\pythonw.exe"; Parameters: """{app}\start\cygnus.py"" schedule refresh"; Check: HadOldLauncher
Filename: "{app}\start\pythonw.exe"; Parameters: """{app}\start\cygnus.py"""; Description: "Start Cygnus"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\start\pythonw.exe"; Parameters: """{app}\start\cygnus.py"" --quit"; RunOnceId: "quit"
Filename: "{app}\start\pythonw.exe"; Parameters: """{app}\start\cygnus.py"" schedule remove"; RunOnceId: "schedule"

; versions that updates added are not in the installer's own list
[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
var
  OldLauncher: Boolean;

function HadOldLauncher: Boolean;
begin
  Result := OldLauncher;
end;

// close a Cygnus that is open, so that its files can be replaced
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
  Start: String;
begin
  Start := ExpandConstant('{app}\start\');
  OldLauncher := FileExists(ExpandConstant('{app}\Cygnus.exe'));
  if FileExists(Start + 'cygnus.py') then
    Exec(Start + 'pythonw.exe', '"' + Start + 'cygnus.py" --quit', '', SW_HIDE, ewWaitUntilTerminated, Code)
  else if OldLauncher then
    Exec(ExpandConstant('{app}\Cygnus.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
