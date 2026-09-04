"""Small, persistent app preferences (US-90, 2026-09-04, AC per Gal: "add
dark mode option in the app UI" -- and, when asked whether the choice
should persist across restarts or reset like the existing font-size
control does, Gal chose "persist across restarts").

Before this module, LogScan had NO persisted user preferences at all --
the existing font-size control (main_window.py's A-/A+ buttons) resets to
100% on every launch, and nothing else was ever meant to be remembered
between runs. Dark mode is different: per Gal's own choice above, it
needs to survive closing and reopening the app, which means it needs
somewhere durable to live.

Deliberately NOT QSettings (Qt's built-in preferences API, which would
store this in the Windows registry / a macOS plist / a Linux config file
depending on platform): this project has an established, already-working
convention for exactly this kind of small persisted state --
search_service.py's `default_db_path()` puts the real database at a
dotfile under the user's home directory (`~/.logscan/logscan.db`),
explicitly NOT via an OS-specific API, specifically so the module stays
plain-Python and unit-testable with plain pytest, no QApplication/qtbot
required (see that function's own docstring). A plain JSON file
alongside it (`~/.logscan/settings.json`) follows the exact same
reasoning, and keeps every piece of LogScan's on-disk state discoverable
in the one place Gal already knows to look (the same folder
app_logging.py's `default_log_dir()` uses for logscan.log).

Kept intentionally tiny and forgiving: a missing, empty, or corrupted
settings file is never a reason to crash the app or lose the user's other
preferences -- `load_dark_mode()` falls back to the documented default
(light mode) on any read/parse problem, and `save_dark_mode()` preserves
whatever OTHER keys (if any, from a future preference) already exist in
the file rather than overwriting the whole thing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from logscan_desktop_app.app_logging import get_logger

logger = get_logger(__name__)

_SETTINGS_FILENAME = "settings.json"
_DARK_MODE_KEY = "dark_mode"


def default_settings_path() -> str:
    """Where the real, persistent settings file lives when the caller
    doesn't override it -- same dotfile folder as the database/log file
    (`~/.logscan/`), created on first use. Not OS-specific on purpose --
    see this module's own docstring."""
    directory = Path.home() / ".logscan"
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory / _SETTINGS_FILENAME)


def _read_all(settings_path: Optional[str] = None) -> dict:
    """Every key currently in the settings file, or {} if it doesn't
    exist yet or can't be parsed -- a fresh install, a hand-edited file,
    or a file corrupted by e.g. the disk filling up mid-write must never
    crash the app or block it from starting; they just mean every
    preference falls back to its own documented default."""
    path = settings_path or default_settings_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            logger.warning("Settings file %s did not contain a JSON object -- ignoring its content", path)
            return {}
        return data
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read settings file %s (%s) -- falling back to defaults", path, exc)
        return {}


def load_dark_mode(settings_path: Optional[str] = None) -> bool:
    """The user's last-saved dark-mode choice, or False (light mode, this
    app's original/default look) if nothing has ever been saved, or the
    saved value isn't a real bool (a hand-edited or corrupted file)."""
    value = _read_all(settings_path).get(_DARK_MODE_KEY, False)
    return value if isinstance(value, bool) else False


def save_dark_mode(dark_mode: bool, settings_path: Optional[str] = None) -> None:
    """Persists the user's dark-mode choice so it's still in effect the
    next time the app starts. Merges into whatever other keys already
    exist in the file (future preferences could live alongside this one)
    rather than overwriting them. A write failure (e.g. a read-only/full
    disk) is logged and otherwise swallowed -- exactly like every other
    "nice to have, never worth crashing over" persistence in this app
    (see search_service.py's record_resume_checkpoint()'s own precedent):
    losing this one preference update costs nothing but reopening in
    whichever mode was active before, never a lost log record."""
    path = settings_path or default_settings_path()
    data = _read_all(settings_path)
    data[_DARK_MODE_KEY] = bool(dark_mode)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError as exc:
        logger.warning("Could not write settings file %s (%s) -- dark mode preference not saved", path, exc)
