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
SetupIconFile=..\dist\cygnus.ico
UninstallDisplayIcon={app}\Cygnus.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=no

[Files]
Source: "..\dist\Cygnus\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\Cygnus"; Filename: "{app}\Cygnus.exe"
Name: "{autodesktop}\Cygnus"; Filename: "{app}\Cygnus.exe"

[Run]
Filename: "{app}\Cygnus.exe"; Description: "Start Cygnus"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\Cygnus.exe"; Parameters: "--quit"; RunOnceId: "quit"
Filename: "{app}\Cygnus.exe"; Parameters: "schedule remove"; RunOnceId: "schedule"

; versions that updates added are not in the installer's own list
[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  if FileExists(ExpandConstant('{app}\Cygnus.exe')) then
    Exec(ExpandConstant('{app}\Cygnus.exe'), '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
