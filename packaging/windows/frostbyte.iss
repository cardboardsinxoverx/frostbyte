; ============================================================================
; FrostByte Windows installer (Inno Setup).
; Bundles a conda-packed environment + the app; conda-unpack relocates the env
; on install. Per-user install (no admin needed). Paths are relative to this
; .iss file, which lives in packaging\windows\.
; ============================================================================
#define AppVer "0.1.0"

[Setup]
AppName=FrostByte
AppVersion={#AppVer}
AppPublisher=cardboardbox
DefaultDirName={localappdata}\FrostByte
DefaultGroupName=FrostByte
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=FrostByte-{#AppVer}-Setup
SetupIconFile=..\..\icons\app\frostbyte.ico
LicenseFile=..\..\LICENSE.txt
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked

[Files]
Source: "..\..\build\FrostByte\env\*"; DestDir: "{app}\env"; Flags: recursesubdirs createallsubdirs
Source: "..\..\build\FrostByte\app\*"; DestDir: "{app}\app"; Flags: recursesubdirs createallsubdirs
Source: "..\..\build\FrostByte\launch.bat"; DestDir: "{app}"

[Icons]
Name: "{group}\FrostByte"; Filename: "{app}\launch.bat"; IconFilename: "{app}\app\icons\app\frostbyte.ico"; WorkingDir: "{app}\app"
Name: "{group}\Uninstall FrostByte"; Filename: "{uninstallexe}"
Name: "{autodesktop}\FrostByte"; Filename: "{app}\launch.bat"; IconFilename: "{app}\app\icons\app\frostbyte.ico"; WorkingDir: "{app}\app"; Tasks: desktopicon

[Run]
; Relocate the bundled conda env to this machine's install dir (one-time).
Filename: "{app}\env\Scripts\conda-unpack.exe"; StatusMsg: "Finalizing the bundled environment (one-time, ~1 min)..."; Flags: runhidden waituntilterminated
