; Inno Setup script for LogScan (US-20: installer/packaging), per Gal:
; "When you can start to work on an exe and upgade installer?" -- Gal
; confirmed he wants a full Inno Setup-based installer with in-place
; upgrade support (preserving ~/.logscan data across upgrades).
;
; MyAppVersion is NOT hardcoded here -- it's passed in at compile time
; from LogScan's own single source of truth, __version__ in
; logscan_desktop_app/__init__.py (see build-windows-installer.yml for
; exactly how that's read and passed as /DMyAppVersion=x.y.z). This file
; only has a fallback default so it can still be compiled manually
; without that define, e.g. for a local test build.
#ifndef MyAppVersion
  #define MyAppVersion "0.0.0-dev"
#endif

#define MyAppName "LogScan"
#define MyAppPublisher "LogScan"
#define MyAppExeName "LogScan.exe"
; Where PyInstaller's --onedir build lands (see logscan.spec).
;
; UPDATE 2026-09-04: this used to read "dist\LogScan", on the assumption
; that Inno Setup resolves relative paths the same way PyInstaller does
; (relative to the process's current working directory, i.e. the repo
; root, since both the PyInstaller and ISCC steps in
; build-windows-installer.yml run from there). That assumption is wrong
; -- Inno Setup resolves relative Source/OutputDir paths relative to the
; .iss SCRIPT's own directory (packaging\), not the compiler process's
; working directory. Real evidence: GitHub Actions run #2 (2026-09-03)
; failed at the "Build installer with Inno Setup" step with "Error on
; line 71 ... No files found matching
; D:\a\logscan\logscan\packaging\dist\LogScan\*" -- ISCC was looking one
; directory too deep, because PyInstaller actually writes to
; <repo root>\dist\LogScan (no --distpath override, so it uses the repo
; root, the process's real CWD), not <repo root>\packaging\dist\LogScan.
; Fixed by going up one level from packaging\ to the repo root first.
#define MyAppSourceDir "..\dist\LogScan"

[Setup]
; This GUID is fixed FOREVER, across every version -- it's how Windows
; and Inno Setup itself recognize "this is the same app, just a newer
; version" and offer an in-place upgrade instead of a confusing
; side-by-side second install. NEVER regenerate this for a version
; bump; only regenerate it if LogScan is ever deliberately relaunched
; as a genuinely different, unrelated product.
AppId={{17F44009-804C-4C78-9F1B-048B0934C024}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; Program Files by default -- a per-machine install (requires admin,
; standard for a real installer). {autopf} resolves to "Program Files"
; on 64-bit Windows automatically -- no manual 32/64-bit branching needed.
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Ship unsigned for v1 -- confirmed with Gal during US-03 (revisit before
; any wider/public release). Windows SmartScreen will show an
; "unrecognized publisher" warning on first run until this is signed --
; expected, not a bug; documented in README.md's installer section too.
OutputBaseFilename=LogScan-Setup-{#MyAppVersion}
; Same script-directory-relative resolution rule as MyAppSourceDir above
; (see its 2026-09-04 comment) -- "installer_output" alone would write
; here to packaging\installer_output\, but build-windows-installer.yml's
; own "Upload installer as a build artifact" step looks for
; installer_output/*.exe relative to the REPO ROOT. Going up one level
; first keeps the two in agreement.
OutputDir=..\installer_output
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; Closes a running LogScan.exe automatically before upgrading, instead
; of failing with a "file in use" error mid-install -- important for
; the in-place-upgrade flow specifically (a user re-running the
; installer while LogScan is still open from before).
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\{#MyAppExeName}
; Minimum Windows version this app has actually been used on (Gal's own
; real machine, per this project's repeated real-log evidence) --
; deliberately not left at Inno's own older default.
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
; Everything PyInstaller's --onedir build produced, recursively --
; this is the ENTIRE app (LogScan.exe plus its bundled Python/Qt
; runtime and dependencies), not just the one .exe.
Source: "{#MyAppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName} now"; Flags: nowait postinstall skipifsilent

; ---------------------------------------------------------------------
; IMPORTANT, why an in-place upgrade preserves Gal's real data with NO
; special migration logic needed here at all: LogScan's own real
; database and log files (search_service.py's default_db_path() /
; app_logging.py) live at Path.home() / ".logscan" -- i.e.
; C:\Users\<you>\.logscan\ on Windows -- which is COMPLETELY OUTSIDE
; this installer's {app} directory (Program Files\LogScan). This
; installer only ever creates/overwrites/removes files under {app} --
; it never touches {userdocs}, {userappdata}, or the user's home folder
; directly -- so a normal upgrade (same AppId, same {app} path,
; [Files] "ignoreversion" replacing the old program files with the new
; ones) can never delete or corrupt ~/.logscan, and neither can a full
; uninstall. This is a property of where the app already stores its
; data, not something this script has to work to guarantee.
; ---------------------------------------------------------------------
