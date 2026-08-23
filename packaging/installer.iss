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
; Where PyInstaller's --onedir build lands (see logscan.spec) -- this
; script is compiled from the repo root, same as the PyInstaller step.
#define MyAppSourceDir "dist\LogScan"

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
OutputDir=installer_output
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
