; Inno Setup script for Toc Memex (v0.3.0 Desktop Beta).
;
; Build order:
;   1. python scripts/build_web_dist.py          ; refresh app/web_dist
;   2. pyinstaller packaging/tocmemex.spec --noconfirm
;   3. ISCC.exe packaging\tocmemex.iss           ; -> packaging/output/TocMemex-Setup.exe
;
; The program goes under Program Files (read-only for a normal user); the
; library lives in %LOCALAPPDATA%\TocMemex and is never touched by the
; installer, so uninstall/reinstall/upgrade cannot take a user's archive.

#define AppName "Toc Memex"
#define AppVersion "0.3.0"
#define AppPublisher "111aligiant"
#define AppExe "TocMemex.exe"
#define DistDir "..\dist\TocMemex"

[Setup]
AppId={{8C1F6F0E-4C2B-4C0E-9F5A-7E3B2D1A6C44}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\Toc Memex
DefaultGroupName=Toc Memex
DisableProgramGroupPage=yes
OutputDir=output
OutputBaseFilename=TocMemex-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
; The desktop window needs the WebView2 runtime; it ships with Windows 11
; and current Windows 10, but older images may lack it.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayIcon={app}\{#AppExe}
MinVersion=10.0

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加图标:"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Toc Memex"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\Toc Memex"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; Do not auto-start after install: a silent first launch would hide the
; window behind the wizard. Offer it, unchecked.
Filename: "{app}\{#AppExe}"; Description: "启动 Toc Memex"; Flags: nowait postinstall skipifsilent unchecked

[UninstallDelete]
; Only the program's own leftovers. The library in %LOCALAPPDATA%\TocMemex
; is deliberately NOT deleted: it is the user's data.
Type: filesandordirs; Name: "{app}\_internal"
