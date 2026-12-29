[Setup]
AppId=AutoMagic
AppName=Auto Magic
AppVersion={#AppVersion}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
DefaultDirName={localappdata}\Programs\AutoMagic
DisableDirPage=yes
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=AutoMagic_Setup
WizardStyle=modern
SetupIconFile=..\build\AutoMagic.ico
UninstallDisplayIcon={app}\AutoMagic.exe,0
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\dist\AutoMagic.exe"; DestDir: "{app}"
Source: "..\dist\AutoMagic.exe"; DestDir: "{app}"; DestName: "Updater.exe"
Source: "..\dist\AutoMagicApp\*"; DestDir: "{app}\versions\{#AppVersion}"; Flags: recursesubdirs createallsubdirs
Source: "..\build\root.json"; DestDir: "{app}"
Source: "..\build\server.txt"; DestDir: "{app}"
Source: "..\build\current.json"; DestDir: "{app}"

[Icons]
Name: "{userdesktop}\Auto Magic"; Filename: "{app}\AutoMagic.exe"; IconFilename: "{app}\AutoMagic.exe"; IconIndex: 0; AppUserModelID: "{#AppUserId}"
Name: "{userprograms}\Auto Magic"; Filename: "{app}\AutoMagic.exe"; IconFilename: "{app}\AutoMagic.exe"; IconIndex: 0; AppUserModelID: "{#AppUserId}"

[Run]
Filename: "{app}\AutoMagic.exe"; Description: "Start Auto Magic"; Flags: postinstall nowait skipifsilent

[Code]
function InitializeSetup(): Boolean;
begin
  Result := not FileExists(ExpandConstant('{localappdata}\Programs\AutoMagic\current.json'));
  if not Result then
    MsgBox('Auto Magic is already installed. Use Check for updates in the app.', mbInformation, MB_OK);
end;
