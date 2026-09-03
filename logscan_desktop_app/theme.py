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
"""

ACCENT = "#2563eb"
ACCENT_DARK = "#1d4ed8"
ACCENT_LIGHT = "#dbeafe"

# Severity/status colors -- (background, foreground). Matches
# claude/us-12-ux-design-notes.md v2 and the wireframe's CSS variables
# exactly: red=ERROR/FATAL/Triggered, yellow=WARN/Acknowledged,
# green=INFO/Resolved.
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


def severity_colors(label: str):
    """(background, foreground) hex pair for a severity/status label.
    Falls back to a neutral grey for anything unrecognized rather than
    raising -- a badge should always render something, never crash the
    view over an unexpected label."""
    return SEVERITY_COLORS.get((label or "").upper(), DEFAULT_BADGE_COLOR)


def build_stylesheet(font_scale: float, nav_object_names: list) -> str:
    """The whole app's QSS, parameterized by the current font scale.
    Re-generated and re-applied to the QApplication every time the user
    clicks A-/A+ (Qt stylesheets don't support live CSS custom
    properties/calc() the way the wireframe's CSS does, so the scale is
    baked into concrete pt values here instead)."""
    base = round(BASE_FONT_PT * font_scale)
    small = max(9, round((BASE_FONT_PT - 1) * font_scale))
    large = round((BASE_FONT_PT + 6) * font_scale)
    title = round((BASE_FONT_PT + 8) * font_scale)

    nav_selector = ", ".join(f"QPushButton#{name}" for name in nav_object_names)
    nav_checked_selector = ", ".join(f"QPushButton#{name}:checked" for name in nav_object_names)
    nav_hover_selector = ", ".join(f"QPushButton#{name}:hover" for name in nav_object_names)

    return f"""
    QMainWindow, #central-widget {{
        background: #eef2fb;
    }}
    QWidget {{
        font-size: {base}pt;
        color: #1f2937;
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
        background: #ffffff;
        border-bottom: 1px solid #cbd5e1;
    }}
    QPushButton#font-dec, QPushButton#font-inc {{
        font-weight: 700;
        padding: 4px 10px;
        border-radius: 4px;
        border: 1px solid #cbd5e1;
        background: #f1f5f9;
        color: {ACCENT_DARK};
    }}
    QPushButton#font-dec:disabled, QPushButton#font-inc:disabled {{
        color: #cbd5e1;
        background: #f8fafc;
    }}
    QLabel#font-scale-label {{
        color: #64748b;
        font-size: {small}pt;
        min-width: 34px;
    }}
    QLabel[viewTitle="true"] {{
        font-size: {title}pt;
        font-weight: 700;
        color: #0f172a;
    }}
    QLabel[viewSubtitle="true"] {{
        color: #64748b;
        font-size: {small}pt;
    }}
    QGroupBox {{
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        margin-top: 12px;
        font-weight: 600;
        padding-top: 10px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
        color: #475569;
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
        background: #ffffff;
        color: #1f2937;
        border: 1px solid #cbd5e1;
        border-radius: 6px;
        padding: 5px 8px;
        selection-background-color: {ACCENT};
        selection-color: #ffffff;
    }}
    QLineEdit:focus {{
        border: 1px solid {ACCENT};
    }}
    QLineEdit:disabled {{
        background: #f1f5f9;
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
        background: #ffffff;
        color: #1f2937;
        border: 1px solid #cbd5e1;
        border-radius: 6px;
        padding: 5px 8px;
        selection-background-color: {ACCENT};
        selection-color: #ffffff;
    }}
    QComboBox:focus {{
        border: 1px solid {ACCENT};
    }}
    QComboBox:disabled {{
        background: #f1f5f9;
        color: #94a3b8;
    }}
    QComboBox::drop-down {{
        border: none;
        width: 20px;
    }}
    QComboBox QAbstractItemView {{
        background: #ffffff;
        color: #1f2937;
        border: 1px solid #cbd5e1;
        outline: none;
        selection-background-color: {ACCENT_LIGHT};
        selection-color: #1f2937;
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
        background: #ffffff;
        border: none;
    }}
    QScrollArea > QWidget > QWidget {{
        background: #ffffff;
    }}
    QListWidget, QTableWidget {{
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        font-size: {base}pt;
    }}
    QListWidget::item {{
        border-bottom: 1px solid #f1f5f9;
    }}
    QHeaderView::section {{
        background: #f8fafc;
        color: #64748b;
        padding: 4px;
        border: none;
        border-bottom: 1px solid #e2e8f0;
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
        background: #f8fafc;
        border: none;
        border-bottom: 1px solid #e2e8f0;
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
        background: #f1f5f9;
        width: 12px;
        margin: 0;
        border: none;
    }}
    QScrollBar::handle:vertical {{
        background: #cbd5e1;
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
        background: #f1f5f9;
        height: 12px;
        margin: 0;
        border: none;
    }}
    QScrollBar::handle:horizontal {{
        background: #cbd5e1;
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
        background: #eef2fb;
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
        background: #e2e8f0;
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
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
    }}
    QPushButton[stackToggle="true"] {{
        border: 1px solid {ACCENT};
        border-radius: 6px;
        color: {ACCENT_DARK};
        background: #ffffff;
        padding: 5px 12px;
        font-size: {small}pt;
        font-weight: 600;
    }}
    QPushButton[stackToggle="true"]:hover {{
        background: {ACCENT_LIGHT};
    }}
    QPlainTextEdit[stackTrace="true"] {{
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 6px;
        font-family: Consolas, monospace;
        font-size: {small}pt;
    }}
    QTextEdit[contextLines="true"] {{
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 6px;
        font-family: Consolas, monospace;
        font-size: {small}pt;
    }}
    QStatusBar {{
        background: #ffffff;
        color: #64748b;
    }}
    QFrame[dropZone="true"] {{
        background: #f8fafc;
        border: 2px dashed {ACCENT};
        border-radius: 10px;
    }}
    QLabel#drop-zone-hint {{
        color: #64748b;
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
