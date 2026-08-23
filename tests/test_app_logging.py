"""Tests for app_logging.py (2026-08-12, per Gal: "can you add ui logs
folder in order to debug such issues in UI?").

Uses an explicit tmp_path log_dir throughout -- setup_logging() defaults
to a real ~/.logscan/logs/ folder, which these tests must never touch
(same reasoning conftest.py's autouse fixture avoids the real
~/.logscan/logscan.db for SearchService tests).

Run with: python -m pytest tests/test_app_logging.py -v
"""

import logging

import pytest

from logscan_desktop_app import app_logging


@pytest.fixture(autouse=True)
def _reset_logging_state(monkeypatch):
    """setup_logging() is deliberately a no-op after its first real call
    (see its docstring) so repeated calls across the app's lifetime never
    duplicate handlers. That means each test here needs a clean slate:
    reset the module's "already configured" flag and strip any handlers
    the "logscan" logger picked up from a previous test."""
    monkeypatch.setattr(app_logging, "_configured", False)
    logger = logging.getLogger(app_logging._LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    yield
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def test_setup_logging_creates_the_log_directory(tmp_path):
    log_dir = tmp_path / "logs"
    assert not log_dir.exists()

    returned = app_logging.setup_logging(log_dir=log_dir)

    assert returned == log_dir
    assert log_dir.is_dir()


def test_setup_logging_writes_a_startup_line_to_the_log_file(tmp_path):
    log_dir = tmp_path / "logs"
    app_logging.setup_logging(log_dir=log_dir)

    log_file = log_dir / "logscan.log"
    assert log_file.exists()
    contents = log_file.read_text(encoding="utf-8")
    assert "LogScan logging started" in contents


def test_get_logger_messages_land_in_the_configured_file(tmp_path):
    log_dir = tmp_path / "logs"
    app_logging.setup_logging(log_dir=log_dir)

    logger = app_logging.get_logger("tests.some_module")
    logger.info("ingest starting: %s", "debug.log")
    logger.warning("add_records: stored 150000/150000 records in 5.766s")

    contents = (log_dir / "logscan.log").read_text(encoding="utf-8")
    assert "ingest starting: debug.log" in contents
    assert "stored 150000/150000 records" in contents
    # The formatter includes the child logger's own name, so a line in
    # logscan.log is traceable back to which module logged it.
    assert "tests.some_module" in contents


def test_setup_logging_is_idempotent_and_does_not_duplicate_handlers(tmp_path):
    log_dir = tmp_path / "logs"
    app_logging.setup_logging(log_dir=log_dir)
    logger_before = logging.getLogger(app_logging._LOGGER_NAME)
    handler_count_before = len(logger_before.handlers)

    # A second call (e.g. a test accidentally calling it twice, or a
    # future code path that calls it defensively) must not attach a
    # second file handler -- that would double-write every log line.
    app_logging.setup_logging(log_dir=log_dir)

    assert len(logger_before.handlers) == handler_count_before


def test_uncaught_exception_is_logged_before_the_default_hook_runs(tmp_path):
    log_dir = tmp_path / "logs"
    app_logging.setup_logging(log_dir=log_dir)

    try:
        raise ValueError("simulated crash for the excepthook test")
    except ValueError:
        import sys

        sys.excepthook(*sys.exc_info())

    contents = (log_dir / "logscan.log").read_text(encoding="utf-8")
    assert "Uncaught exception" in contents
    assert "simulated crash for the excepthook test" in contents


def test_default_log_dir_is_a_logs_subfolder_next_to_the_database():
    # Mirrors search_service.default_db_path()'s ~/.logscan/logscan.db --
    # same dotfile folder, its own logs/ subfolder, so both land in one
    # place a person would think to look.
    directory = app_logging.default_log_dir()
    assert directory.name == "logs"
    assert directory.parent.name == ".logscan"
