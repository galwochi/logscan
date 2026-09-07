"""Tests for IssuesView's v4.8 real-data wiring (US-09 clustering + US-11
ranking via DetectionService). Placeholder-mode behavior (no
detection_service, nothing ingested yet) is already covered by
test_design_v2.py's test_issue_row_click_shows_detail_with_stack_trace
and test_shell_navigation.py -- these tests focus on what's new: real
ranked issues, real detail-panel lookups against actually-stored records,
and auto-refresh when a new file finishes ingesting.

v4.9.149 (2026-09-07) adds
`test_issue_detail_context_lines_uses_background_worker_for_a_real_db` --
covers the fix described in issues_view.py's own module docstring update
and `_context_lines_records()`'s docstring (the detail panel's
context-lines lookup used to block the UI thread synchronously; now
mirrors explorer_view.py's own ContextLinesWorker-backed version). Every
other test in this file uses `SearchService(db_path=":memory:")`, which
takes the direct-call bypass branch and would never exercise, or catch a
regression back out of, the new background-worker path -- this is the
only test in the file that uses a real file-backed db for that reason.

Run with: python -m pytest tests/test_issues_view.py -v
"""

import logging
from datetime import datetime, timedelta

from PySide6.QtWidgets import QWidget

from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.sample_data import TOP_ISSUES, TOTAL_ISSUE_COUNT
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.views.issues_view import IssuesView

BASE = datetime(2026, 8, 11, 9, 0, 0)


def _log_line(dt, severity, message, stack=None):
    ts = dt.strftime("%Y-%m-%d %H:%M:%S,000")
    line = f"{ts} {severity} - {message}"
    if stack:
        line += "\n" + "\n".join(f"\tat {frame}" for frame in stack)
    return line


def _ingest(tmp_path, filename, lines):
    path = tmp_path / filename
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ingest_file(str(path))


def test_issues_view_with_no_detection_service_shows_placeholder(qtbot):
    view = IssuesView()
    qtbot.addWidget(view)
    assert view.issues_list.count() == len(TOP_ISSUES)
    # US-91 (2026-09-04): the generic "Placeholder shell"/"Real ranked
    # list" descriptive sentences were removed -- the subtitle is now only
    # ever populated with a real truncation warning (never applicable in
    # placeholder mode), so it stays empty/hidden here.
    assert view.subtitle.text() == ""
    assert view.subtitle.isHidden()
    assert view.title.text() == f"Issues ({TOTAL_ISSUE_COUNT})"


def test_issues_view_with_a_detection_service_but_no_records_shows_placeholder(qtbot):
    # Same as above, but proves it's has_any_records() that gates real
    # mode, not merely "was a detection_service passed in at all" -- a
    # freshly-constructed, still-empty SearchService must still fall back.
    service = SearchService(db_path=":memory:")
    detection = DetectionService(service)
    view = IssuesView(detection_service=detection, search_service=service)
    qtbot.addWidget(view)
    assert view.subtitle.text() == ""
    assert view.subtitle.isHidden()


def test_issues_view_shows_real_ranked_issues_once_data_exists(qtbot, tmp_path):
    service = SearchService(db_path=":memory:")
    detection = DetectionService(service)
    lines = []
    for i in range(4):
        lines.append(
            _log_line(
                BASE + timedelta(minutes=i),
                "ERROR",
                f"java.lang.Exception: timeout calling gateway for user {1000 + i}",
                stack=["com.example.Foo.bar(Foo.java:10)"],
            )
        )
    result = _ingest(tmp_path, "payment-service.log", lines)
    service.add_records(result.records)

    view = IssuesView(detection_service=detection, search_service=service)
    qtbot.addWidget(view)

    assert view.issues_list.count() == 1, "4 occurrences of the same normalized error must cluster into ONE issue row"
    assert view.title.text() == "Issues (1)"
    # US-91: no truncation applies here (only 1 clustered issue) -- the
    # subtitle stays empty/hidden, same as placeholder mode, now that the
    # generic "Real ranked list" descriptive sentence is gone.
    assert view.subtitle.text() == ""
    assert view.subtitle.isHidden()

    assert view.detail_panel.isHidden()
    first_item = view.issues_list.item(0)
    view._on_row_clicked(first_item)
    assert not view.detail_panel.isHidden()


def test_issues_view_detail_panel_shows_a_real_representative_occurrence(qtbot, tmp_path):
    """The detail panel must show a REAL source path/stack trace/context
    lines from an actual stored occurrence -- not the placeholder's
    synthetic sample_stack_trace()/sample_context_lines() text -- once
    real data exists."""
    service = SearchService(db_path=":memory:")
    detection = DetectionService(service)
    lines = [
        _log_line(
            BASE, "ERROR", "java.lang.Exception: timeout calling gateway",
            stack=["com.example.Foo.bar(Foo.java:10)"],
        )
    ]
    result = _ingest(tmp_path, "payment-service.log", lines)
    file_path = str((tmp_path / "payment-service.log").resolve())
    service.add_records(result.records)

    view = IssuesView(detection_service=detection, search_service=service)
    qtbot.addWidget(view)
    view._on_row_clicked(view.issues_list.item(0))

    source_path_label = view.detail_panel.findChild(QWidget, "issue-source-path-label")
    assert source_path_label is not None
    assert file_path in source_path_label.text()

    stack_panel = view.detail_panel.findChild(QWidget, "issue-stack-panel")
    assert stack_panel is not None
    assert "com.example.Foo.bar" in stack_panel.text_edit.toPlainText()


def test_issues_view_auto_refreshes_when_a_new_file_is_ingested(qtbot, tmp_path):
    service = SearchService(db_path=":memory:")
    detection = DetectionService(service)
    store = IngestedStore()

    view = IssuesView(detection_service=detection, search_service=service, store=store)
    qtbot.addWidget(view)
    assert view.subtitle.text() == ""

    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: boom")]
    result = _ingest(tmp_path, "app.log", lines)
    service.add_records(result.records)
    store.add_result(result)  # fires resultsChanged -- same signal ExplorerView already listens to

    # US-91: still no truncation (only 1 real issue) -- subtitle stays
    # empty; issues_list actually reflecting the real record is the signal
    # this left placeholder mode.
    assert view.subtitle.text() == ""
    assert view.issues_list.count() == 1


def test_clicking_a_placeholder_row_after_real_data_has_since_arrived_does_not_crash(qtbot, tmp_path):
    # v4.9.9 (real crash caught by the app's own crash log, AC per Gal):
    # AttributeError: 'PlaceholderIssue' object has no attribute 'issue'.
    # Reproduces the exact race -- the list is built while still in
    # placeholder mode (each row's data is a PlaceholderIssue), then real
    # records arrive WITHOUT the list itself being rebuilt yet (this is
    # the realistic gap: a background ingest finishing between render and
    # click), then the placeholder row is clicked. The old code decided
    # which detail renderer to use from the database's current state
    # (now real) rather than the row's own data (still a PlaceholderIssue)
    # and crashed reaching for `.issue` on it.
    service = SearchService(db_path=":memory:")
    detection = DetectionService(service)
    view = IssuesView(detection_service=detection, search_service=service)
    qtbot.addWidget(view)
    assert view.subtitle.text() == ""
    placeholder_item = view.issues_list.item(0)

    result = _ingest(tmp_path, "app.log", [_log_line(BASE, "ERROR", "java.lang.Exception: boom")])
    service.add_records(result.records)  # has_any_records() is now True -- view._rebuild() NOT called

    view._on_row_clicked(placeholder_item)  # must not raise
    assert not view.detail_panel.isHidden()


# ==== v4.9.13: Issues row clicks are logged (AC per Gal: "add more logs
# for every step in the app flow ... easy to understand and
# troubleshoot") ====

def test_clicking_a_real_issue_row_logs_which_issue_was_clicked(qtbot, tmp_path, caplog):
    service = SearchService(db_path=":memory:")
    detection = DetectionService(service)
    result = _ingest(tmp_path, "payment-service.log", [
        _log_line(BASE, "ERROR", "java.lang.Exception: timeout calling gateway")
    ])
    service.add_records(result.records)

    view = IssuesView(detection_service=detection, search_service=service)
    qtbot.addWidget(view)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    view._on_row_clicked(view.issues_list.item(0))

    matches = [r for r in caplog.records if "Issues: row clicked" in r.message]
    assert len(matches) == 1
    # error_type/sample_message, whichever _render_real_detail() itself
    # would use as this issue's heading -- both start with this prefix.
    assert "java.lang.Exception" in matches[0].message
    assert "1x occurrences" in matches[0].message


# ==== v4.9.149: the detail panel's context-lines lookup now runs off the
# UI thread for a real (file-backed) database, mirroring the ContextLines
# Worker fix v4.9.13 already applied to Explorer's equivalent click path
# -- see issues_view.py's `_context_lines_records()` for the real-evidence
# writeup (a genuine 16.482s block on [MainThread], root-caused via Gal's
# own logscan.log, direct confirmation this view had the exact same
# never-fixed gap) ====

def test_issue_detail_context_lines_uses_background_worker_for_a_real_db(qtbot, tmp_path):
    """Every other test in this file uses `SearchService(db_path=":memory:")`,
    which takes `_context_lines_records()`'s direct-call bypass branch (the
    same branch this method used unconditionally before this fix) -- so
    none of them would ever exercise, or catch a regression back out of,
    the new ContextLinesWorker + nested-QEventLoop path. This test uses a
    REAL file-backed db specifically to force that path, with enough
    nearby log lines that `context_lines()` returns real surrounding
    context (not the <=1-row placeholder fallback), and confirms the
    detail panel ends up showing that real data end-to-end -- proving the
    background lookup actually completed and its result made it back to
    the UI, not just that it didn't crash or hang."""
    db_path = str(tmp_path / "issues_real.db")
    service = SearchService(db_path=db_path)
    detection = DetectionService(service)
    lines = [
        _log_line(BASE, "INFO", "connection pool warming up"),
        _log_line(
            BASE + timedelta(seconds=1), "ERROR", "java.lang.Exception: timeout calling gateway",
            stack=["com.example.Foo.bar(Foo.java:10)"],
        ),
        _log_line(BASE + timedelta(seconds=2), "INFO", "retrying request"),
    ]
    result = _ingest(tmp_path, "payment-service.log", lines)
    file_path = str((tmp_path / "payment-service.log").resolve())
    service.add_records(result.records)

    view = IssuesView(detection_service=detection, search_service=service)
    qtbot.addWidget(view)
    # A real (non-":memory:") db_path also makes `_rebuild()` itself
    # genuinely async (US-84/v4.9.128 -- RankedIssuesWorker on a
    # background thread, `__init__` returns before it's done), unlike
    # every other test in this file, which uses ":memory:" and gets a
    # populated list synchronously. Wait for the real list to land before
    # clicking into it.
    qtbot.waitUntil(lambda: view.issues_list.count() > 0, timeout=5000)
    view._on_row_clicked(view.issues_list.item(0))

    source_path_label = view.detail_panel.findChild(QWidget, "issue-source-path-label")
    assert source_path_label is not None
    assert file_path in source_path_label.text()

    context_text_edit = view.detail_panel.findChild(QWidget, "issue-context-lines")
    assert context_text_edit is not None
    rendered = context_text_edit.toPlainText()
    assert "connection pool warming up" in rendered
    assert "retrying request" in rendered


def test_clicking_a_placeholder_issue_row_is_also_logged(qtbot, caplog):
    service = SearchService(db_path=":memory:")
    detection = DetectionService(service)
    view = IssuesView(detection_service=detection, search_service=service)
    qtbot.addWidget(view)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    view._on_row_clicked(view.issues_list.item(0))

    matches = [r for r in caplog.records if "Issues: placeholder row clicked" in r.message]
    assert len(matches) == 1
