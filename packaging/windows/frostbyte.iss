; ============================================================================
; FrostByte Windows installer (Inno Setup).
; Bundles a conda-packed environment + the app; conda-unpack relocates the env
; on install. Per-user install (no admin needed). Paths are relative to this
; .iss file, which lives in packaging\windows\.
;
; THE VERSION IS NOT TYPED HERE. It is read at compile time from VERSION at the
; repo root -- the single source every consumer derives from (see fb_version.py
; for the why). Bump that file and the installer follows; there is no longer an
; AppVer to forget.
; ============================================================================
#define VerFile FileOpen("..\..\VERSION")
#define AppVer Trim(FileRead(VerFile))
#expr FileClose(VerFile)
#if AppVer == ""
  #error VERSION at the repo root is empty or missing -- cannot build the installer
#endif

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
Source: "..\..\build\FrostByte\finalize_env.bat"; DestDir: "{app}"

[Icons]
Name: "{group}\FrostByte"; Filename: "{app}\launch.bat"; IconFilename: "{app}\app\icons\app\frostbyte.ico"; WorkingDir: "{app}\app"
Name: "{group}\Uninstall FrostByte"; Filename: "{uninstallexe}"
Name: "{autodesktop}\FrostByte"; Filename: "{app}\launch.bat"; IconFilename: "{app}\app\icons\app\frostbyte.ico"; WorkingDir: "{app}\app"; Tasks: desktopicon

[UninstallDelete]
; App updates (fb_appupdate) are trees the APP writes beside the installed one,
; so the uninstaller has no record of them. An upgrade leaves them alone on
; purpose: fb_launchpick ignores a tree staged against a different installed
; version, and the app cleans up what it no longer needs.
Type: filesandordirs; Name: "{app}\app-versions"

[Run]
; Relocate the bundled conda env to this machine's install dir (one-time).
; Run via finalize_env.bat, which puts the env's DLL dirs on PATH first --
; conda-unpack.exe needs VCRUNTIME140.dll (bundled in the env, absent on a clean
; Windows box), and can't find it when launched bare.
Filename: "{cmd}"; Parameters: "/C ""{app}\finalize_env.bat"""; StatusMsg: "Finalizing the bundled environment (one-time, ~1 min)..."; Flags: runhidden waituntilterminated
