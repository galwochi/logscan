"""Tests for the US-81 (2026-09-02) "own_log" tag: detecting that a
record's source is LogScan's own rotated operational log file
(~/.logscan/logs/logscan.log, rotated as logscan.log.1 .. .5 -- see
app_logging.py's default_log_dir()), so it can be excluded from Log
Explorer's default "latest" ranking (see test_own_log_index.py and
test_search_service.py's own US-81 section for the search-side fix).

Real evidence: Gal's own screenshot of Log Explorer's default view showing
18 straight rows all from `logscan.log` itself -- LogScan's own log,
which Gal separately watches as a Source to help debug the app --
crowding out every one of his actually-imported files, because that
file's own lines always carry the current wall-clock second as their
(genuinely-parsed, not fallback) timestamp while the app is running.

Run with: python -m pytest tests/test_own_log_detection.py -v
"""

import pytest

from logscan_desktop_app._vendored_ingestion.normalizer import _is_own_log_source
from logscan_desktop_app.ingest_pipeline import ingest_file


@pytest.mark.parametrize(
    "file_path",
    [
        "C:/Users/galwo/.logscan/logs/logscan.log",
        "C:/Users/galwo/.logscan/logs/logscan.log.1",
        "C:/Users/galwo/.logscan/logs/logscan.log.5",
        "/home/gal/.logscan/logs/logscan.log",
        r"C:\Users\galwo\.logscan\logs\logscan.log",  # backslash form, defensive
    ],
)
def test_is_own_log_source_matches_the_real_documented_location(file_path):
    assert _is_own_log_source(file_path) is True


@pytest.mark.parametrize(
    "file_path",
    [
        "",
        "C:/LocalLOGS/access_n_NW_Logs/logscan.log",  # same basename, wrong location entirely
        "C:/Users/galwo/logs/logscan.log",  # missing the .logscan parent
        "C:/Users/galwo/.logscan/logscan.log",  # missing the logs parent
        "C:/Users/galwo/.logscan/logs/other_app.log",  # right location, wrong basename
        "C:/Users/galwo/.logscan/logs/logscan.log.txt",  # basename doesn't match the rotation shape
        "C:/some/other/project/logs/logscan.logger",  # basename near-miss
    ],
)
def test_is_own_log_source_rejects_everything_else(file_path):
    assert _is_own_log_source(file_path) is False


def test_own_log_tag_attached_end_to_end_via_real_ingest(tmp_path):
    """The full pipeline, not just the unit-level helper: a file living at
    the real documented location gets "own_log" attached to every record,
    regardless of which real format its own lines happen to match."""
    log_dir = tmp_path / ".logscan" / "logs"
    log_dir.mkdir(parents=True)
    path = log_dir / "logscan.log"
    path.write_text(
        "2026-09-02 15:23:52 WARNING [Dummy-154] logscan.logscan_desktop_app.search_service: "
        "add_records: stored 20000/20000 records in 9.171s\n"
        "2026-09-02 15:23:53 INFO    [MainThread] logscan.logscan_desktop_app.main_window: "
        "Navigated: explorer -> add-logs\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert not result.error
    assert len(result.records) == 2
    for record in result.records:
        assert "own_log" in record.tags


def test_own_log_tag_not_attached_to_an_unrelated_file_with_the_same_content_shape(tmp_path):
    """The exact same line SHAPE (a Python-logging-style timestamped line),
    but NOT at LogScan's own documented log location -- must never be
    tagged own_log just because it superficially looks like one."""
    path = tmp_path / "some_other_app.log"
    path.write_text(
        "2026-09-02 15:23:52 WARNING [Worker-1] someotherapp.module: unrelated message\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert not result.error
    assert len(result.records) == 1
    assert "own_log" not in result.records[0].tags
