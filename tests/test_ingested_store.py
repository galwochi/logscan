"""Tests for IngestedStore's resultsChanged throttling (2026-08-13, AC per
Gal: "not responding again", root-caused via a real logscan.log showing a
245-file batch import of C:/Users/.../AppData/Local -- every single file
finishing ingestion fired a full, synchronous Explorer/Issues/Alert Center
rebuild, some individually over 2 seconds once enough records had piled
up. See ingested_store.py's own module-level comment for the full
reasoning, including why this is a synchronous wall-clock throttle and NOT
a QTimer-based debounce (a QTimer version was tried earlier the same day
for a related issue, broke a production assumption, and caused a real
segfault in test teardown -- documented there so it isn't re-attempted).

Run with: python -m pytest tests/test_ingested_store.py -v
"""

from logscan_desktop_app.ingest_pipeline import IngestResult
from logscan_desktop_app.ingested_store import IngestedStore


def _result(name: str) -> IngestResult:
    return IngestResult(file_path=f"/tmp/{name}")


def test_first_ever_add_result_always_emits_immediately(qtbot):
    store = IngestedStore()
    with qtbot.waitSignal(store.resultsChanged, timeout=1000):
        store.add_result(_result("first.log"))


def test_rapid_back_to_back_add_result_calls_collapse_into_fewer_emits(qtbot):
    # Simulates the batch-import case: many files finishing well within
    # the throttle window, one right after another, with no real time
    # passing between them (exactly what a fast folder scan looks like).
    store = IngestedStore()
    emit_count = {"n": 0}
    store.resultsChanged.connect(lambda: emit_count.__setitem__("n", emit_count["n"] + 1))

    for i in range(20):
        store.add_result(_result(f"file{i}.log"))

    # The first call always emits (see test above); the other 19, arriving
    # with no real wall-clock time between them, must NOT each also emit --
    # that's the whole fix. Some tolerance (< 20) rather than an exact "1"
    # keeps this from being flaky if the test machine is unusually slow.
    assert emit_count["n"] < 20
    assert emit_count["n"] >= 1
    # Every result is still recorded regardless of whether its own
    # notification was throttled away -- throttling only ever affects the
    # UI-refresh SIGNAL, never the underlying data.
    assert len(store.results) == 20


def test_force_notify_always_emits_even_mid_throttle_window(qtbot):
    # Mirrors add_logs_view.py's _finish_file: force_notify=True is passed
    # for the last file in a queue, specifically so a batch import never
    # ends on a throttled-away, stale-looking final state.
    store = IngestedStore()
    store.add_result(_result("first.log"))  # first-ever emit, starts the throttle window

    emit_count = {"n": 0}
    store.resultsChanged.connect(lambda: emit_count.__setitem__("n", emit_count["n"] + 1))
    store.add_result(_result("second.log"))  # immediately after -- throttled, no emit expected
    assert emit_count["n"] == 0

    store.add_result(_result("last.log"), force_notify=True)
    assert emit_count["n"] == 1


def test_results_still_ordered_most_recent_first_even_when_notification_is_throttled(qtbot):
    # Throttling only ever affects the resultsChanged SIGNAL -- every
    # result is still appended to the real underlying list immediately,
    # in order, regardless of whether its own notification fired.
    store = IngestedStore()
    store.add_result(_result("first.log"))
    store.add_result(_result("second.log"))  # throttled -- no signal -- but still stored

    assert [r.file_path for r in store.results] == ["/tmp/second.log", "/tmp/first.log"]
