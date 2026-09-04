"""Small reusable UI building blocks shared across the four views:
severity/status badges and the expandable stack-trace panel. Centralizing
these here (rather than duplicating badge/expand logic in each view) is
what keeps colors and expand/collapse behavior consistent everywhere --
the same reasoning as the wireframe's shared `renderStackTrace()` and
`.badge-*` CSS classes (see claude/us-12-ux-design-notes.md v2).
"""

import html

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from logscan_desktop_app import theme


def make_severity_badge(label: str) -> QLabel:
    """A small solid-color chip, e.g. red ERROR / yellow WARN / green
    INFO -- matches the wireframe's `.badge-*` classes 1:1. Fine for the
    small, fixed-size lists (Top Issues, Active Alerts, Add Logs' Recently
    Added) that use it via make_badge_row() -- for a QTableWidget that can
    hold hundreds of thousands of ingested log rows, use
    severity_table_item() instead (see its docstring for why)."""
    bg, fg = theme.severity_colors(label)
    badge = QLabel((label or "").upper())
    badge.setObjectName(f"badge-{(label or '').lower()}")
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setStyleSheet(
        f"background-color: {bg}; color: {fg}; border-radius: 4px; "
        f"padding: 2px 9px; font-weight: 700;"
    )
    return badge


def severity_table_item(label: str) -> QTableWidgetItem:
    """A QTableWidgetItem colored like make_severity_badge(), but WITHOUT
    wrapping a real QWidget (QLabel + container + QHBoxLayout) around it.

    Why this exists (AC per Gal 2026-08-12: a 50MB/~480K-record log file
    left the app "Not Responding" for minutes): Log Explorer used to give
    every row's severity cell a full custom widget via
    QTableWidget.setCellWidget(). That's the right call for a handful of
    rows, but each one constructs a real QWidget + layout + child QLabel
    and hands it to Qt's item-view machinery -- construction cost that's
    trivial once, and ruinous 480,000 times over (measured: never
    finished in 100s+ headlessly for a 50MB file's worth of rows; plain
    colored QTableWidgetItems for the same row count measured ~22s, and
    that's what made capping the number of rendered rows -- see
    explorer_view.py's MAX_TABLE_ROWS_PER_FILE -- still worth doing on
    top of this fix rather than a substitute for it). A QTableWidgetItem
    is just a data object Qt's existing table-cell painting already knows
    how to draw with a background/foreground color -- no extra widget,
    no extra layout, no extra event handling per row.
    """
    bg, fg = theme.severity_colors(label)
    item = QTableWidgetItem((label or "").upper())
    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    item.setBackground(QBrush(QColor(bg)))
    item.setForeground(QBrush(QColor(fg)))
    font = item.font()
    font.setWeight(QFont.Weight.Bold)
    item.setFont(font)
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


def make_badge_row(badge_label: str, text: str, meta: str = "") -> QWidget:
    """A list-row widget: [colored badge] [primary text] [optional meta,
    right-aligned] -- the composite widget used via QListWidget.setItemWidget
    for the Top Issues / Active Alerts / Issues / Alert Center rows."""
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(8, 4, 8, 4)
    layout.setSpacing(10)

    layout.addWidget(make_severity_badge(badge_label))

    label = QLabel(text)
    label.setWordWrap(False)
    layout.addWidget(label, stretch=1)

    if meta:
        meta_label = QLabel(meta)
        meta_label.setStyleSheet("color: #64748b;")
        layout.addWidget(meta_label)

    return row


class StackTracePanel(QWidget):
    """Collapsed-by-default multi-line stack trace with a Show more/less
    toggle. AC per Gal (2026-08-11): exception/error stack traces need to
    be expandable to show more lines. Mirrors the wireframe's
    renderStackTrace() behavior (fixed collapsed height, toggle button
    whose label includes the line count) so the real app and the
    wireframe agree on what "expandable" looks like.
    """

    COLLAPSED_HEIGHT = 90

    def __init__(self, full_text: str, testid_prefix: str, parent: QWidget = None) -> None:
        super().__init__(parent)
        self.setObjectName(f"{testid_prefix}-stack-panel")
        self._expanded = False
        self._line_count = len(full_text.splitlines())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.text_edit = QPlainTextEdit(full_text)
        self.text_edit.setObjectName(f"{testid_prefix}-stack-trace")
        self.text_edit.setProperty("stackTrace", True)
        self.text_edit.setReadOnly(True)
        self.text_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text_edit.setMaximumHeight(self.COLLAPSED_HEIGHT)
        layout.addWidget(self.text_edit)

        self.toggle_button = QPushButton()
        self.toggle_button.setObjectName(f"{testid_prefix}-stack-toggle")
        self.toggle_button.setProperty("stackToggle", True)
        self.toggle_button.clicked.connect(self.toggle)
        layout.addWidget(self.toggle_button, alignment=Qt.AlignmentFlag.AlignLeft)

        self._update_button_text()

    def toggle(self) -> None:
        self._expanded = not self._expanded
        self.text_edit.setMaximumHeight(16_777_215 if self._expanded else self.COLLAPSED_HEIGHT)
        self._update_button_text()

    def is_expanded(self) -> bool:
        return self._expanded

    def _update_button_text(self) -> None:
        self.toggle_button.setText(
            "▲ Show less" if self._expanded else f"▼ Show full stack trace ({self._line_count} lines)"
        )


class ContextLinesPanel(QWidget):
    """Collapsed-by-default panel showing the log lines immediately
    before and after an error/exception -- not the exception's own stack
    trace, but the surrounding activity in the same log stream. AC per
    Gal (2026-08-11): "add 25 lines of the trace before and after the
    errors/exception ... in order to give the person who debugs the
    issue to understand what occurred before and after" (widened to 150
    lines before/after per Gal 2026-08-12). Mirrors
    StackTracePanel's collapsed-height/toggle-button pattern so both
    expandable panels behave identically; the target (error) line is
    highlighted so it's easy to find inside the 51-line window.

    Enlarged 2026-08-12 (AC per Gal: "fix the surrounding lines context
    window and make more wider" -- reported happening in every tab that
    shows a record detail, i.e. wherever this shared panel is used, not
    view-specific): COLLAPSED_HEIGHT roughly doubled (90 -> 180px, ~3-4
    visible lines -> ~7-8) so meaningfully more context is visible before
    needing "Show more", and both this panel and its QTextEdit now
    explicitly request a horizontal Expanding size policy rather than
    relying on Qt's default -- belt-and-suspenders so this can never end
    up narrower than the detail panel around it regardless of theme/OS
    quirks in exactly how NoWrap content reports its size hint.
    """

    COLLAPSED_HEIGHT = 180

    def __init__(self, lines, testid_prefix: str, parent: QWidget = None) -> None:
        super().__init__(parent)
        self.setObjectName(f"{testid_prefix}-context-panel")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._expanded = False
        self._lines = list(lines)
        self._line_count = len(self._lines)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        heading = QLabel("Surrounding log context")
        # US-90 (2026-09-04): moved off a hardcoded inline color onto the
        # shared secondaryText style class (see theme.py's own docstring)
        # so this repaints correctly when dark mode is toggled.
        heading.setStyleSheet("font-weight: 600;")
        heading.setProperty("secondaryText", True)
        layout.addWidget(heading)

        self.text_edit = QTextEdit()
        self.text_edit.setObjectName(f"{testid_prefix}-context-lines")
        self.text_edit.setProperty("contextLines", True)
        self.text_edit.setReadOnly(True)
        self.text_edit.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.text_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.text_edit.setMaximumHeight(self.COLLAPSED_HEIGHT)
        self.text_edit.setHtml(self._render_html())
        layout.addWidget(self.text_edit)

        self.toggle_button = QPushButton()
        self.toggle_button.setObjectName(f"{testid_prefix}-context-toggle")
        self.toggle_button.setProperty("stackToggle", True)
        self.toggle_button.clicked.connect(self.toggle)
        layout.addWidget(self.toggle_button, alignment=Qt.AlignmentFlag.AlignLeft)

        self._update_button_text()

    def toggle(self) -> None:
        self._expanded = not self._expanded
        self.text_edit.setMaximumHeight(16_777_215 if self._expanded else self.COLLAPSED_HEIGHT)
        self._update_button_text()

    def is_expanded(self) -> bool:
        return self._expanded

    def target_index(self) -> int:
        """Index of the highlighted error/exception line within the
        window -- exposed mainly so tests can confirm the target line
        (not just some line) is present and correctly flagged."""
        return next(i for i, line in enumerate(self._lines) if line.is_target)

    def _update_button_text(self) -> None:
        self.toggle_button.setText(
            "▲ Show less"
            if self._expanded
            else f"▼ Show surrounding log context ({self._line_count} lines)"
        )

    def _render_html(self) -> str:
        rows = []
        for line in self._lines:
            bg, _fg = theme.severity_colors(line.severity)
            marker = "&gt;&gt;&gt;&#160;" if line.is_target else "&#160;&#160;&#160;&#160;"
            row_style = (
                f"background-color:{theme.ACCENT_LIGHT}; border-left:4px solid {bg}; padding-left:4px;"
                if line.is_target
                else "padding-left:8px;"
            )
            rows.append(
                f'<div style="{row_style} white-space:pre;">'
                f"{marker}{line.timestamp} "
                f'<span style="color:{bg}; font-weight:700;">{line.severity:<5}</span> '
                f"{html.escape(line.source)}  {html.escape(line.message)}"
                f"</div>"
            )
        return (
            '<div style="font-family: \'Courier New\', monospace; font-size: 9pt;">'
            + "".join(rows)
            + "</div>"
        )


def make_source_path_row(path: str, testid_prefix: str) -> QWidget:
    """Full file path + two quick actions to jump to the actual file (AC
    per Gal 2026-08-11: "add full file path in order to give the user
    quick link to the full log file"). "Open file" launches it in the OS
    default app; "Copy path" is a no-fuss fallback for when that's not
    what someone wants (e.g. they'd rather paste the path into their own
    editor/terminal). Neither action can fail loudly -- a missing file or
    no registered default app shows a small inline status message instead
    of raising, consistent with this app's "never crash the view" pattern.
    """
    row = QWidget()
    row.setObjectName(f"{testid_prefix}-source-path-row")
    outer = QVBoxLayout(row)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(2)

    line = QWidget()
    layout = QHBoxLayout(line)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)

    label = QLabel(path)
    label.setObjectName(f"{testid_prefix}-source-path-label")
    # US-90 (2026-09-04): moved off a hardcoded inline color onto the
    # shared secondaryText style class (see theme.py's own docstring) so
    # this repaints correctly when dark mode is toggled.
    label.setStyleSheet("font-family: Consolas, monospace;")
    label.setProperty("secondaryText", True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    layout.addWidget(label, stretch=1)

    status_label = QLabel("")
    status_label.setObjectName(f"{testid_prefix}-source-path-status")
    status_label.setStyleSheet("font-size: 9pt;")
    status_label.setVisible(False)

    open_button = QPushButton("📂 Open file")
    open_button.setObjectName(f"{testid_prefix}-open-file")
    open_button.setProperty("stackToggle", True)
    open_button.clicked.connect(lambda: _open_file(path, status_label))
    layout.addWidget(open_button)

    copy_button = QPushButton("📋 Copy path")
    copy_button.setObjectName(f"{testid_prefix}-copy-path")
    copy_button.setProperty("stackToggle", True)
    copy_button.clicked.connect(lambda: _copy_path(path, status_label))
    layout.addWidget(copy_button)

    outer.addWidget(line)
    outer.addWidget(status_label)

    return row


def _open_file(path: str, status_label: QLabel) -> None:
    ok = QDesktopServices.openUrl(QUrl.fromLocalFile(path))
    if ok:
        status_label.setVisible(False)
    else:
        status_label.setStyleSheet("font-size: 9pt; color: #e53935;")
        status_label.setText(
            "Couldn't open this file -- it may not exist on this machine, "
            "or there's no default app registered for it."
        )
        status_label.setVisible(True)


def _copy_path(path: str, status_label: QLabel) -> None:
    clipboard = QApplication.clipboard()
    if clipboard is not None:
        clipboard.setText(path)
    status_label.setStyleSheet("font-size: 9pt; color: #16a34a;")
    status_label.setText("Path copied to clipboard.")
    status_label.setVisible(True)
