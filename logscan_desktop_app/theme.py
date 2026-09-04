"""Shared visual theme for the desktop shell.

Carries the US-12 v2 wireframe's design requirements (Gal, 2026-08-11)
into the real PySide6 app, approved for this shell in the same
conversation ("Great you can proceed"):

1. More colorful overall (referencing IObit Advanced SystemCare's
   clean-but-colorful consumer-app look).
2. Severity color coding: ERROR=red, WARN=yellow, INFO=green.
3. 12pt minimum font size, adjustable by the user.
(A 5th requirement -- expandable stack traces -- lives in widgets.py's
StackTracePanel, and a follow-up requirement -- 150 lines of surrounding
log context before/after an error (widened from 25 per Gal 2026-08-12) --
lives in widgets.py's ContextLinesPanel. Neither lives here, but both use
this module's severity_colors().)

Centralizing colors/fonts in one stylesheet-builder (rather than inline
styles scattered across each view) is what lets a single font-scale
change apply consistently everywhere -- same reasoning as the
wireframe's CSS custom properties (`--font-scale`, `--sev-error-bg`, …).

US-90 (2026-09-04, AC per Gal: "add dark mode option in the app UI").
Every background/border/neutral-text color this module's QSS previously
hardcoded as a single literal is now looked up from one of two palette
dicts (`_LIGHT_PALETTE`/`_DARK_PALETTE`) below, keyed by semantic role
(`bg`, `surface`, `text`, `text_muted`, ...) rather than by its literal
hex value -- `build_stylesheet()` picks the palette to use from its new
`dark_mode` argument. Three families of color are DELIBERATELY left
unparameterized, unchanged in both modes:

  1. ACCENT/ACCENT_DARK/ACCENT_LIGHT -- the app's one brand accent color
     stays the same regardless of theme (matches how most dark-mode
     implementations keep a single brand hue, only the neutral chrome
     around it adapts).
  2. SEVERITY_COLORS -- these are already vivid, saturated hues
     (red/amber/green) chosen for their own contrast against either a
     light or dark neutral backdrop; nothing about the wireframe's
     "ERROR=red, WARN=yellow, INFO=green" requirement is theme-specific.
  3. The sidebar (QFrame#sidebar and everything inside it) -- it was
     ALREADY a fixed dark navy (#0f172a) in light mode (a permanent dark
     navigation rail, the same idea VS Code's activity bar uses), so it
     needs no change for dark mode at all; light mode's sidebar and dark
     mode's sidebar are pixel-identical.

The new `QLabel[secondaryText="true"]` rule (see build_stylesheet() below)
is a new shared style class, following this file's own established
`viewTitle`/`viewSubtitle`/`stackToggle`/`stackTrace`/`contextLines`/
`dropZone` idiom (a Qt dynamic property + attribute selector, rather than
each caller hardcoding its own inline `setStyleSheet()` color): several
views (issues_view.py, explorer_view.py, add_logs_view.py, widgets.py)
had their own `label.setStyleSheet("color: #475569;")` calls
for a muted/secondary caption -- #475569 (slate-600) reads fine on a light
background but has poor contrast against a dark one. Moving these onto
this shared property means they repaint correctly the moment dark mode is
toggled, via the exact same "rebuild the whole app stylesheet and
reapply it" mechanism that already makes the A-/A+ font-scale control
live-update every existing themed widget (see main_window.py's
`_apply_theme()`) -- no per-view rewiring needed. The lighter grays used
elsewhere for tertiary/disabled text (#94a3b8, #64748b) and the semantic
status colors (error/warning/success reds/ambers/greens used inline in a
few views) were checked directly and already read acceptably on both a
light and a dark background, so those were deliberately left as plain
inline styles, unchanged.
"""

# ---- Brand accent -- same in both themes, see module docstring ----
ACCENT = "#2563eb"
ACCENT_DARK = "#1d4ed8"
ACCENT_LIGHT = "#dbeafe"

# Severity/status colors -- (background, foreground). Matches
# claude/us-12-ux-design-notes.md v2 and the wireframe's CSS variables
# exactly: red=ERROR/FATAL/Triggered, yellow=WARN/Acknowledged,
# green=INFO/Resolved. Same in both themes, see module docstring.
SEVERITY_COLORS = {
    "ERROR": ("#e53935", "#ffffff"),
    "FATAL": ("#8e0000", "#ffffff"),
    "WARN": ("#ffca28", "#7a5b00"),
    "INFO": ("#43a047", "#ffffff"),
    "TRIGGERED": ("#e53935", "#ffffff"),
    "ACKNOWLEDGED": ("#ffca28", "#7a5b00"),
    "RESOLVED": ("#43a047", "#ffffff"),
}
DEFAULT_BADGE_COLOR = ("#94a3b8", "#ffffff")

# Adjustable text size -- AC: "font size needs to be adjustable by the
# user." 1.0 = 100% = BASE_FONT_PT (the stated 12pt floor); scale only
# ever goes up from there, mirroring the wireframe's --font-scale.
BASE_FONT_PT = 12
FONT_SCALE_MIN = 1.0
FONT_SCALE_MAX = 1.5
FONT_SCALE_STEP = 0.1

# US-90: the two neutral-chrome palettes build_stylesheet() draws from.
# Every key here is a semantic ROLE, not a color name -- the actual hex
# values differ per mode, but what each role is USED for (see
# build_stylesheet() below) stays identical between the two, which is
# what keeps every existing QSS selector's structure unchanged and lets
# this diff stay a pure find-the-literal/replace-with-a-lookup change.
#
#   bg            -- the main window/dialog background
#   surface       -- the "card" background: inputs, tables, group boxes,
#                    the topbar, the status bar, the detail panel
#   surface_alt   -- a slightly recessed surface: table headers, the
#                    stack-trace/context-lines text panes, the drop zone
#   surface_muted -- the most recessed surface: disabled inputs, the
#                    scrollbar track
#   border        -- a subtle divider/outline (group boxes, tables, the
#                    detail panel, table headers, the splitter handle)
#   border_strong -- a more visible functional border (inputs, the topbar
#                    bottom edge, the font-scale buttons, scrollbar
#                    handles)
#   text          -- default body text color
#   text_strong   -- headings (view titles)
#   text_muted    -- secondary/muted captions -- both the QSS-driven
#                    font-scale-label/table-header/status-bar text AND
#                    the new QLabel[secondaryText="true"] rule these
#                    views' own inline styles now opt into (see module
#                    docstring)
#   accent_text   -- an accent-colored (not neutral-gray) label/border on
#                    top of `surface`, e.g. the A-/A+ buttons and the
#                    stack-trace expand/collapse toggle
#   accent_hover  -- a light accent-tinted hover background for a button
#                    that already uses `accent_text` for its resting color
#   popup_select_bg / popup_select_fg -- a combo-box popup's highlighted
#                    row (a distinct color from ACCENT's own selection
#                    styling on QLineEdit/the closed QComboBox, matching
#                    this rule's own pre-existing, pre-dark-mode choice)
_LIGHT_PALETTE = {
    "bg": "#eef2fb",
    "surface": "#ffffff",
    "surface_alt": "#f8fafc",
    "surface_muted": "#f1f5f9",
    "border": "#e2e8f0",
    "border_strong": "#cbd5e1",
    "text": "#1f2937",
    "text_strong": "#0f172a",
    "text_muted": "#64748b",
    "accent_text": ACCENT_DARK,
    "accent_hover": ACCENT_LIGHT,
    "popup_select_bg": ACCENT_LIGHT,
    "popup_select_fg": "#1f2937",
}
_DARK_PALETTE = {
    "bg": "#0b1220",
    "surface": "#1e293b",
    "surface_alt": "#172236",
    "surface_muted": "#111827",
    "border": "#334155",
    "border_strong": "#475569",
    "text": "#e2e8f0",
    "text_strong": "#f8fafc",
    # Reuses the sidebar's own existing light-on-dark nav-text color
    # (#cbd5e1, unchanged from the light theme -- see the sidebar's own
    # selectors below) rather than inventing a new gray, so a muted label
    # on a dark surface reads exactly like the sidebar's own dimmed nav
    # labels already do.
    "text_muted": "#cbd5e1",
    # Sky-400 -- a bright, readable blue against a dark surface, replacing
    # ACCENT_DARK (a MUCH darker blue tuned for a white background, which
    # would have poor contrast against `surface`'s dark navy).
    "accent_text": "#60a5fa",
    "accent_hover": "#1e3a5f",
    "popup_select_bg": "#1e3a5f",
    "popup_select_fg": "#e2e8f0",
}


def severity_colors(label: str):
    """(background, foreground) hex pair for a severity/status label.
    Falls back to a neutral grey for anything unrecognized rather than
    raising -- a badge should always render something, never crash the
    view over an unexpected label."""
    return SEVERITY_COLORS.get((label or "").upper(), DEFAULT_BADGE_COLOR)


def build_stylesheet(font_scale: float, nav_object_names: list, dark_mode: bool = False) -> str:
    """The whole app's QSS, parameterized by the current font scale and
    (US-90) light/dark mode. Re-generated and re-applied to the
    QApplication every time the user clicks A-/A+ OR toggles dark mode
    (Qt stylesheets don't support live CSS custom properties/calc() the
    way the wireframe's CSS does, so both the scale and the palette are
    baked into concrete values here instead, on every call).

    `dark_mode` defaults to False so every pre-existing call site (and
    this project's own test suite) keeps generating exactly the same
    light-theme QSS it always has, unless it explicitly opts in."""
    p = _DARK_PALETTE if dark_mode else _LIGHT_PALETTE

    base = round(BASE_FONT_PT * font_scale)
    small = max(9, round((BASE_FONT_PT - 1) * font_scale))
    large = round((BASE_FONT_PT + 6) * font_scale)
    title = round((BASE_FONT_PT + 8) * font_scale)

    nav_selector = ", ".join(f"QPushButton#{name}" for name in nav_object_names)
    nav_checked_selector = ", ".join(f"QPushButton#{name}:checked" for name in nav_object_names)
    nav_hover_selector = ", ".join(f"QPushButton#{name}:hover" for name in nav_object_names)

    return f"""
    QMainWindow, #central-widget {{
        background: {p['bg']};
    }}
    QWidget {{
        font-size: {base}pt;
        color: {p['text']};
    }}
    QFrame#sidebar {{
        background: #0f172a;
    }}
    QLabel#sidebar-app-label {{
        color: #ffffff;
        font-size: {title}pt;
        font-weight: 700;
    }}
    {nav_selector} {{
        text-align: left;
        padding: 10px 16px;
        border: none;
        border-left: 3px solid transparent;
        color: #cbd5e1;
        background: transparent;
        font-size: {base}pt;
    }}
    {nav_hover_selector} {{
        background: #1e293b;
        color: #ffffff;
    }}
    {nav_checked_selector} {{
        background: {ACCENT};
        color: #ffffff;
        font-weight: 600;
        border-left: 3px solid #60a5fa;
    }}
    QLabel#nav-badge {{
        background: #f97316;
        color: #ffffff;
        border-radius: 8px;
        padding: 1px 6px;
        font-weight: 700;
        font-size: {small}pt;
    }}
    QFrame#topbar {{
        background: {p['surface']};
        border-bottom: 1px solid {p['border_strong']};
    }}
    QPushButton#font-dec, QPushButton#font-inc, QPushButton#dark-mode-toggle {{
        font-weight: 700;
        padding: 4px 10px;
        border-radius: 4px;
        border: 1px solid {p['border_strong']};
        background: {p['surface_muted']};
        color: {p['accent_text']};
    }}
    QPushButton#font-dec:disabled, QPushButton#font-inc:disabled {{
        color: {p['border_strong']};
        background: {p['surface_alt']};
    }}
    QLabel#font-scale-label {{
        color: {p['text_muted']};
        font-size: {small}pt;
        min-width: 34px;
    }}
    QLabel[viewTitle="true"] {{
        font-size: {title}pt;
        font-weight: 700;
        color: {p['text_strong']};
    }}
    QLabel[viewSubtitle="true"] {{
        color: {p['text_muted']};
        font-size: {small}pt;
    }}
    /* US-90: shared "muted secondary caption" style class -- see this
    module's own docstring for why this exists (several views' own inline
    `setStyleSheet("color: #475569;")` calls, replaced with
    `label.setProperty("secondaryText", True)`, now repaint correctly on
    every dark-mode toggle instead of staying stuck at a light-mode-only
    hardcoded color). */
    QLabel[secondaryText="true"] {{
        color: {p['text_muted']};
    }}
    /* US-90: explorer_view.py's small always-visible "?" syntax-hint badge
    (see its own comment there) hardcoded BOTH a text color (#475569) and a
    border color (#cbd5e1) in one inline setStyleSheet() call -- unlike the
    other secondaryText conversions in this file, its border needed to move
    here too, since #cbd5e1 is this exact palette's own light-mode
    `border_strong` value: leaving it hardcoded would have kept drawing a
    light-mode-only ring around the badge after switching to dark mode. */
    QLabel#explorer-search-help {{
        color: {p['text_muted']};
        border: 1px solid {p['border_strong']};
    }}
    QGroupBox {{
        background: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 8px;
        margin-top: 12px;
        font-weight: 600;
        padding-top: 10px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
        color: {p['text_muted']};
    }}
    /* Added 2026-08-12 (AC per Gal: search box rendering with a black
    background, and a black block over the "Source" filter label).
    QLineEdit and QScrollArea were the only two widget types this app
    uses that theme.py never styled at all -- every unstyled widget falls
    back to the OS/Qt default palette instead of this app's light theme,
    which was rendering as black/near-black on Gal's machine. Every text
    input in the app (the query box, the since/until fields) shares this
    one rule, so this fixes all of them at once, not just the query box. */
    QLineEdit {{
        background: {p['surface']};
        color: {p['text']};
        border: 1px solid {p['border_strong']};
        border-radius: 6px;
        padding: 5px 8px;
        selection-background-color: {ACCENT};
        selection-color: #ffffff;
    }}
    QLineEdit:focus {{
        border: 1px solid {ACCENT};
    }}
    QLineEdit:disabled {{
        background: {p['surface_muted']};
        color: #94a3b8;
    }}
    /* Added 2026-08-31 (AC per Gal: "Please open new bug to fix the black
    background in the date and time picker" -- a real screenshot of Log
    Explorer's "Time range" preset dropdown open, showing "All time"/
    "Last 1 hour"/"Last 24 hours"/"Last 7 days" on a near-black background
    with barely-visible text). Same bug class, same root cause, as every
    other rule in this block: QComboBox was never styled here at all, so
    both its closed/collapsed box AND its open popup list fell back to the
    OS/Qt default (dark) palette instead of this app's light theme -- the
    exact "unstyled widget renders in a dark OS palette" pattern already
    fixed for QLineEdit/QScrollArea/QTableCornerButton/QScrollBar/QDialog/
    QSplitter above, just never yet hit for QComboBox until now. Two real
    combo boxes exist in this app today (explorer_view.py's Time range
    preset picker, alert_rules_dialog.py's rule-type picker) -- both
    inherit this one app-wide rule automatically, same as every other
    widget-type selector in this file, so neither (nor any future
    QComboBox) needs its own styling call. The popup itself is a SEPARATE
    top-level widget in Qt (not a child of the combo box in the normal
    parent/stylesheet-inheritance sense), so it needs its own explicit
    `QComboBox QAbstractItemView` selector -- styling just the closed box
    would have left the open dropdown list still falling back to the dark
    OS default, which is exactly what Gal's screenshot shows. */
    QComboBox {{
        background: {p['surface']};
        color: {p['text']};
        border: 1px solid {p['border_strong']};
        border-radius: 6px;
        padding: 5px 8px;
        selection-background-color: {ACCENT};
        selection-color: #ffffff;
    }}
    QComboBox:focus {{
        border: 1px solid {ACCENT};
    }}
    QComboBox:disabled {{
        background: {p['surface_muted']};
        color: #94a3b8;
    }}
    QComboBox::drop-down {{
        border: none;
        width: 20px;
    }}
    QComboBox QAbstractItemView {{
        background: {p['surface']};
        color: {p['text']};
        border: 1px solid {p['border_strong']};
        outline: none;
        selection-background-color: {p['popup_select_bg']};
        selection-color: {p['popup_select_fg']};
    }}
    /* Same reasoning as QLineEdit above -- the Source filter's checkbox
    list is wrapped in a QScrollArea (see explorer_view.py's
    _build_filter_panel()) that was never styled, so its viewport
    defaulted to the same wrong dark background, visually overlapping the
    "Source" QGroupBox title right above it. Styling both the QScrollArea
    frame and its viewport (the generic `> QWidget > QWidget` selector is
    the standard Qt stylesheet idiom for reaching a scroll area's content
    widget) covers any current or future scroll area in the app. */
    QScrollArea {{
        background: {p['surface']};
        border: none;
    }}
    QScrollArea > QWidget > QWidget {{
        background: {p['surface']};
    }}
    QListWidget, QTableWidget {{
        background: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 8px;
        font-size: {base}pt;
    }}
    QListWidget::item {{
        border-bottom: 1px solid {p['surface_muted']};
    }}
    QHeaderView::section {{
        background: {p['surface_alt']};
        color: {p['text_muted']};
        padding: 4px;
        border: none;
        border-bottom: 1px solid {p['border']};
        font-size: {small}pt;
    }}
    /* Added 2026-08-13 (AC per Gal: a black square in the top-left corner
    of Log Explorer's results table, where the row-number gutter meets the
    "Timestamp" column header). Same root cause as the QLineEdit/QScrollArea
    black-background bug fixed in v4.5 -- QTableWidget's small "select all"
    corner button is its own separate widget type that QHeaderView::section
    above doesn't reach, and theme.py never styled it, so it fell back to
    the OS/Qt default (dark) palette instead of matching the header row
    right next to it. */
    QTableCornerButton::section {{
        background: {p['surface_alt']};
        border: none;
        border-bottom: 1px solid {p['border']};
    }}
    /* Added 2026-08-13 (round 2 -- AC per Gal: a NEW black bar spotted
    below Log Explorer's results table, past the last visible row, after
    the corner-button fix above already shipped). Same bug class again,
    different widget: QTableWidget's built-in scrollbars are QScrollBar,
    a completely different widget type from QScrollArea (which WAS styled
    above) -- theme.py never styled QScrollBar at all, so once a table had
    enough rows to actually show a scrollbar, it fell back to the OS/Qt
    default dark palette, exactly like QLineEdit/QScrollArea/
    QTableCornerButton did before their own fixes. Qt stylesheets need
    every QScrollBar sub-control addressed explicitly or it renders half
    -styled -- add-line/sub-line (the little arrow buttons at each end)
    are hidden entirely (width/height: 0px) for a flatter, more modern
    look consistent with the rest of this theme, rather than styling
    arrows that would otherwise also risk falling back unstyled. Applies
    app-wide, not just to Explorer's results table -- any other
    QAbstractScrollArea-based widget (QListWidget, a future QTextEdit,
    etc.) was exposed to the exact same risk. */
    QScrollBar:vertical {{
        background: {p['surface_muted']};
        width: 12px;
        margin: 0;
        border: none;
    }}
    QScrollBar::handle:vertical {{
        background: {p['border_strong']};
        min-height: 24px;
        border-radius: 5px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: #94a3b8;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
        border: none;
        background: none;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
    }}
    QScrollBar:horizontal {{
        background: {p['surface_muted']};
        height: 12px;
        margin: 0;
        border: none;
    }}
    QScrollBar::handle:horizontal {{
        background: {p['border_strong']};
        min-width: 24px;
        border-radius: 5px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: #94a3b8;
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
        border: none;
        background: none;
    }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
    }}
    /* Added 2026-08-13, alongside the Source picker dialog (see
    explorer_view.py's SourcePickerDialog): a plain QDialog is a top-level
    window, not a child of QMainWindow/#central-widget, so it doesn't pick
    up that rule's background and would otherwise be exposed to the same
    "unstyled widget renders in a dark OS palette" risk as QLineEdit/
    QScrollArea/QTableCornerButton above -- styled proactively here rather
    than waiting for a screenshot to confirm it happens again. */
    QDialog {{
        background: {p['bg']};
    }}
    /* Added 2026-08-13, alongside Log Explorer's new results/detail
    QSplitter (AC per Gal: "bottom window get cut need to enlarge it").
    Same "unstyled widget renders in a dark OS palette" risk as
    QScrollBar/QTableCornerButton/QDialog above -- QSplitter's handle is
    yet another widget type this stylesheet never mentioned, so it would
    have fallen back to Qt's default dark handle the first time Gal's
    Windows machine ever rendered one, exactly like every prior instance
    of this same bug class this session. Styled proactively here rather
    than waiting for another screenshot. */
    QSplitter::handle {{
        background: {p['border']};
    }}
    QSplitter::handle:vertical {{
        height: 6px;
    }}
    QSplitter::handle:horizontal {{
        width: 6px;
    }}
    QSplitter::handle:hover {{
        background: #94a3b8;
    }}
    QFrame#detail-panel {{
        background: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 8px;
    }}
    QPushButton[stackToggle="true"] {{
        border: 1px solid {ACCENT};
        border-radius: 6px;
        color: {p['accent_text']};
        background: {p['surface']};
        padding: 5px 12px;
        font-size: {small}pt;
        font-weight: 600;
    }}
    QPushButton[stackToggle="true"]:hover {{
        background: {p['accent_hover']};
    }}
    QPlainTextEdit[stackTrace="true"] {{
        background: {p['surface_alt']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        font-family: Consolas, monospace;
        font-size: {small}pt;
    }}
    QTextEdit[contextLines="true"] {{
        background: {p['surface_alt']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        font-family: Consolas, monospace;
        font-size: {small}pt;
    }}
    QStatusBar {{
        background: {p['surface']};
        color: {p['text_muted']};
    }}
    QFrame[dropZone="true"] {{
        background: {p['surface_alt']};
        border: 2px dashed {ACCENT};
        border-radius: 10px;
    }}
    QLabel#drop-zone-hint {{
        color: {p['text_muted']};
        font-size: {large}pt;
        font-weight: 600;
    }}
    QPushButton#add-logs-browse {{
        margin-top: 10px;
        padding: 8px 18px;
        border-radius: 6px;
        border: none;
        background: {ACCENT};
        color: #ffffff;
        font-weight: 600;
        font-size: {base}pt;
    }}
    QPushButton#add-logs-browse:hover {{
        background: {ACCENT_DARK};
    }}
    """
