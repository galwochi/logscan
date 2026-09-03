"""Tests for plain domain-list detection (US-78, 2026-09-02), per Gal's
own explicit instruction after opening US-78 for `zeus_dga_domains.log`:
"reg. zeus files if its not logs please don't parse it and skipp this
file with message to the user."

Real evidence: Gal's own `zeus_dga_domains1.txt` upload -- 31,000 lines,
every single one a bare dotted-hostname token
(`1aofh7lcccs3i1dud6zm1vc2qb9.com`) with nothing else on the line, no
timestamp, no severity concept anywhere in the format (a Zeus/GameOver
Zeus DGA threat-intel wordlist, not an event log). Without a dedicated
skip, every one of those 31,000 lines fell through to the generic/
unrecognized path and got a fabricated "now" timestamp + UNKNOWN
severity (normalizer.py's timestamp_fallback mechanism -- see US-77's
own writeup), exactly what Gal's screenshots showed.

Same "detect a real, mechanical, conservative content signal and skip
cleanly with a clear message" precedent as US-29's binary-file detection
right above this in ingest_pipeline.py -- content-shape-based, not
filename-based, so any similarly-shaped file gets the same treatment
regardless of what it's called, and a genuine log file is never wrongly
skipped just because its name happens to mention "zeus" or similar.

Run with: python -m pytest tests/test_domain_list_detection.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file


def _domain_lines(n, tld="com"):
    return "\n".join(f"{'abc123def456'[: (i % 12) + 3]}{i}.{tld}" for i in range(n)) + "\n"


def test_a_real_zeus_dga_shaped_file_is_skipped_cleanly(tmp_path):
    # Real lines, verbatim, from Gal's own zeus_dga_domains1.txt.
    real_lines = (
        "1aofh7lcccs3i1dud6zm1vc2qb9.com\n"
        "1btboplmahbjw6um2301vlmanz.net\n"
        "15ie40ezcj63p1vkn2dxgfdnb1.biz\n"
        "1mxvqgcwokayr1bkjiqt1te6s5n.org\n"
        "10da6rnyms1rhmth5g61agt22r.com\n"
        "mkhgkjd9fuz0s3q0j95qqe33.net\n"
        "mn9e51wj2zat1jb852owcp0s.org\n"
        "qfjv352zuy8b1o1kj551kgvy1.net\n"
        "xlhgwi1wst3zz1ou8j07k5vmvc.com\n"
        "xsnuy11pvobpb10teffx109dmgz.org\n"
        "qxk0241kfe0rh1d484o4170o7hc.biz\n"
        "vhe6mw1tgotx53p5gb4z83odz.net\n"
        "1sq8gkn1ykr6jw8te6ap1sttq44.com\n"
        "1xge4hj1y5h9tz18z5x7qsr4w0s.net\n"
        "114kc7t1r8ie9c1b7x9vo1lvbaws.biz\n"
    )
    path = tmp_path / "zeus_dga_domains.log"
    path.write_text(real_lines, encoding="utf-8")

    result = ingest_file(str(path))

    assert result.error, "a plain domain-list file must come back as a clear, explained skip, not a silent success"
    assert "domain" in result.error.lower()
    assert len(result.records) == 0
    assert result.total_count == 0


def test_no_record_is_ever_stored_for_a_domain_list_file(tmp_path):
    # The actual defect being fixed: before this change, every one of
    # these lines would have produced a fabricated-timestamp,
    # UNKNOWN-severity "record". After the fix: exactly zero.
    path = tmp_path / "zeus_dga_domains.log"
    path.write_text(_domain_lines(30), encoding="utf-8")

    result = ingest_file(str(path))

    assert result.total_count == 0
    assert result.records == []


def test_domain_list_shape_is_detected_regardless_of_filename(tmp_path):
    # Content-shape-based, not filename-based -- same reasoning as
    # _looks_like_binary_content's own docstring.
    path = tmp_path / "some_other_wordlist.txt"
    path.write_text(_domain_lines(20, tld="net"), encoding="utf-8")

    result = ingest_file(str(path))

    assert result.error
    assert "domain" in result.error.lower()


def test_a_file_with_too_few_lines_to_be_confident_is_not_guessed_at(tmp_path):
    # Fewer than _DOMAIN_LIST_MIN_SAMPLE_LINES (10) non-blank lines --
    # too small a sample to be a confident signal either way, so this
    # must NOT be skipped as a domain list (falls through to the normal
    # ingestion path instead, same as any other short file).
    path = tmp_path / "short.log"
    path.write_text(_domain_lines(5), encoding="utf-8")

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 5


def test_an_ordinary_text_log_is_completely_unaffected(tmp_path):
    path = tmp_path / "plain.log"
    path.write_text("2026-01-01 00:00:00 INFO app: started\n" * 20, encoding="utf-8")

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 20


def test_a_log_with_one_non_domain_shaped_line_is_not_treated_as_a_domain_list(tmp_path):
    # Requiring EVERY sampled line to match is what makes this a safe,
    # conservative signal -- a single real log-shaped line (timestamp +
    # message, not a bare dotted hostname) anywhere in the sample must
    # disqualify the whole file from being skipped.
    lines = _domain_lines(20).splitlines()
    lines.insert(5, "2026-01-01 00:00:00 INFO app: this is a real log line, not a domain")
    path = tmp_path / "mixed.log"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 21


def test_a_missing_file_still_gets_its_own_clear_error_not_a_domain_list_one(tmp_path):
    path = tmp_path / "does_not_exist.log"

    result = ingest_file(str(path))

    assert result.error
    assert "domain" not in result.error.lower()


def test_zeus_dga_uploaded_file_end_to_end(tmp_path):
    # The actual real file Gal uploaded -- confirms the fix against real,
    # complete evidence, not just a hand-built excerpt.
    import os

    real_path = (
        "/root/.claude/uploads/f6ae70da-5105-5355-9d4a-92b194eb3e2a/"
        "3d224467-1788336482902_zeus_dga_domains1.txt"
    )
    if not os.path.exists(real_path):
        import pytest

        pytest.skip("real uploaded file not present in this environment")

    result = ingest_file(real_path)

    assert result.error
    assert "domain" in result.error.lower()
    assert result.total_count == 0
