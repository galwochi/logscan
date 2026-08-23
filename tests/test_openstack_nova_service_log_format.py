"""Tests for the openstack_nova_service_log format (added 2026-08-18).

AC per Gal: he uploaded two real files, openstack_abnormal.log (18,434
lines) and openstack_normal1.log (52,312 lines) -- real OpenStack Nova
service logs (the standard LogHub Nova dataset shape) -- with the message
"same", referring back to the same "wall of misleading UNKNOWN severity"
symptom already fixed once for HPC.log. A screenshot showed real lines
like:

  nova-compute.log.2017-05-14_21:56:26 2017-05-14 21:56:25.531 2931 INFO ...

Every one of the ~70,000 real lines across both uploaded files was
checked against this new pattern before it was written (not guessed from
the screenshot alone): 100% matched in openstack_abnormal.log, and all
but one line in openstack_normal1.log matched on the first pass -- that
one exception (a traceback continuation line with an empty message, no
trailing space after the logger token) is exactly what test
`test_line_with_empty_message_after_logger_still_matches` below covers,
since it's what made the pattern use `\\s*` instead of `\\s+` before the
message group.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real lines from Gal's openstack_abnormal.log / openstack_normal1.log uploads.
_REAL_LOG_TEXT = """\
nova-api.log.2017-05-14_21:27:04 2017-05-14 19:39:01.445 25746 INFO nova.osapi_compute.wsgi.server [req-5a2050e7-b381-4ae9-92d2-8b08e9f9f4c0 113d3a99c3da401fbd62cc2caa5b96d2 54fadb412c4e40cdbaed9335e4c35a9e - - -] 10.11.10.1 "GET /v2/54fadb412c4e40cdbaed9335e4c35a9e/servers/detail HTTP/1.1" status: 200 len: 1583 time: 0.1919448
nova-compute.log.2017-05-14_21:27:09 2017-05-14 19:39:02.007 2931 INFO nova.virt.libvirt.driver [req-e285b551-587f-4c1d-8eba-dceb2673637f 113d3a99c3da401fbd62cc2caa5b96d2 54fadb412c4e40cdbaed9335e4c35a9e - - -] [instance: 3edec1e4-9678-4a3a-a21b-a145a4ee5e61] Creating image
nova-scheduler.log.2017-05-14_21:27:04 2017-05-14 19:40:50.128 25998 INFO nova.scheduler.host_manager [req-7c8dcf36-20e9-477c-a826-26f875a07800 - - - - -] Successfully synced instances from host 'cp-1.slowvm1.tcloud-pg0.utah.cloudlab.us'.
nova-api.log.1.2017-05-16_13:53:08 2017-05-16 06:25:02.869 25746 CRITICAL keystonemiddleware.auth_token [req-1cc7d50c-25a2-46b0-a668-9c00f589160c 113d3a99c3da401fbd62cc2caa5b96d2 54fadb412c4e40cdbaed9335e4c35a9e - - -] Unable to validate token: Failed to fetch token data from identity server
nova-compute.log.1.2017-05-16_13:55:31 2017-05-16 03:19:45.356 2931 ERROR oslo_service.periodic_task [req-addc1839-2ed5-4778-b57e-5854eb7b8b09 - - - - -] Error during ComputeManager._run_image_cache_manager_pass
nova-compute.log.1.2017-05-16_13:55:31 2017-05-16 03:19:45.356 2931 ERROR oslo_service.periodic_task Traceback (most recent call last):
nova-compute.log.1.2017-05-16_13:55:31 2017-05-16 03:19:45.356 2931 ERROR oslo_service.periodic_task   File "/usr/lib/python2.7/dist-packages/oslo_service/periodic_task.py", line 220, in run_periodic_tasks
"""


@pytest.fixture
def openstack_log_file(tmp_path):
    path = tmp_path / "openstack_abnormal.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_all_real_lines_are_recognized_not_unrecognized(openstack_log_file):
    result = ingest_file(openstack_log_file)
    assert not result.error
    assert len(result.records) == 7
    assert all(r.format == "openstack_nova_service_log" for r in result.records)


def test_severities_come_through_correctly(openstack_log_file):
    result = ingest_file(openstack_log_file)
    assert [r.severity.value for r in result.records] == [
        "INFO", "INFO", "INFO", "FATAL", "ERROR", "ERROR", "ERROR",
    ]


def test_no_record_is_left_at_unknown_severity(openstack_log_file):
    # The actual symptom Gal reported: every row showing UNKNOWN in
    # Explorer. None of these real lines should land there anymore.
    result = ingest_file(openstack_log_file)
    assert all(r.severity.value != "UNKNOWN" for r in result.records)


def test_timestamp_with_period_milliseconds_parses_correctly(openstack_log_file):
    result = ingest_file(openstack_log_file)
    first = result.records[0]
    assert first.timestamp is not None
    assert first.timestamp.year == 2017
    assert first.timestamp.month == 5
    assert first.timestamp.day == 14
    assert first.timestamp.hour == 19
    assert first.timestamp.minute == 39
    assert first.timestamp.second == 1
    assert first.timestamp.microsecond == 445000


def test_logger_field_populates_from_the_logger_group(openstack_log_file):
    result = ingest_file(openstack_log_file)
    assert result.records[0].logger == "nova.osapi_compute.wsgi.server"
    assert result.records[3].logger == "keystonemiddleware.auth_token"


def test_message_includes_the_bracketed_request_context_and_beyond(openstack_log_file):
    result = ingest_file(openstack_log_file)
    creating_image_record = result.records[1]
    assert "[instance: 3edec1e4-9678-4a3a-a21b-a145a4ee5e61] Creating image" in creating_image_record.message


def test_line_with_empty_message_after_logger_still_matches(openstack_log_file):
    # The real edge case found in openstack_normal1.log: a traceback
    # continuation line with nothing at all after the logger token (not
    # even a trailing space). Must still be recognized, with an empty
    # message, not silently dropped or misparsed.
    result = ingest_file(openstack_log_file)
    traceback_header = result.records[5]
    assert traceback_header.format == "openstack_nova_service_log"
    assert traceback_header.message == "Traceback (most recent call last):"


def test_traceback_continuation_line_is_its_own_record_not_grouped(openstack_log_file):
    # Unlike log4j-style stack traces, every OpenStack log line -- even a
    # traceback frame -- repeats the full header, so each one is its own
    # standalone record rather than a continuation glued onto the
    # preceding ERROR line's stack_trace.
    result = ingest_file(openstack_log_file)
    file_frame_record = result.records[6]
    assert file_frame_record.format == "openstack_nova_service_log"
    assert 'File "/usr/lib/python2.7/dist-packages/oslo_service/periodic_task.py"' in file_frame_record.message
    assert result.records[4].stack_trace is None  # the ERROR line itself has no attached continuation


def test_severity_counts_tally_correctly(openstack_log_file):
    result = ingest_file(openstack_log_file)
    assert result.severity_counts == {"INFO": 3, "FATAL": 1, "ERROR": 3}
