"""Tests for the hdfs_datanode_namenode_log format (US-61, added 2026-08-26).

Gal opened US-61 with "Please add US to add support in hdfs.log parsing,"
then it sat blocked -- confirmed still open when he later asked "does
hdfs.log was fixed already" -- on getting a real sample of his actual
HDFS.log lines (see claude/us-61-hdfs-datanode-namenode-log-format-notes.md).
He then pasted two large, real excerpts (not a screenshot, not a guess) of
actual HDFS.log lines. Both are the standard LogHub/loghub public HDFS_v1
dataset shape: Apache Hadoop HDFS DataNode/NameNode (FSNamesystem) log
output covering block-replication activity.

These tests use the real pasted lines verbatim as fixtures, same
"real bug/real data" convention as every other format-support fix in this
project (see e.g. test_spark_log4j_slash_timestamp_format.py).

Run with: python -m pytest tests/test_hdfs_datanode_namenode_log_format.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real lines, verbatim, from Gal's first pasted HDFS.log sample.
_HDFS_SAMPLE_1 = (
    "081109 203518 143 INFO dfs.DataNode$DataXceiver: Receiving block "
    "blk_-1608999687919862906 src: /10.250.19.102:54106 dest: /10.250.19.102:50010\n"
    "081109 203518 35 INFO dfs.FSNamesystem: BLOCK* NameSystem.allocateBlock: "
    "/mnt/hadoop/mapred/system/job_200811092030_0001/job.jar. blk_-1608999687919862906\n"
    "081109 203519 143 INFO dfs.DataNode$PacketResponder: PacketResponder 1 for "
    "block blk_-1608999687919862906 terminating\n"
)

# Real lines, verbatim, from Gal's second pasted HDFS.log sample ("hdfs example").
_HDFS_SAMPLE_2 = (
    "081111 082109 26 INFO dfs.FSNamesystem: BLOCK* NameSystem.addStoredBlock: "
    "blockMap updated: 10.250.10.6:50010 is added to blk_-1608999687919862906 size 91178\n"
    "081111 082109 24259 INFO dfs.DataNode$DataTransfer: 10.250.10.6:50010:Transmitted "
    "block blk_-1608999687919862906 to /10.250.10.6:50010\n"
)


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


def test_hdfs_sample_lines_are_matched_not_unrecognized(tmp_path):
    result = _ingest(tmp_path, "HDFS.log", _HDFS_SAMPLE_1 + _HDFS_SAMPLE_2)
    assert not result.error
    assert len(result.records) == 5
    assert all(r.format == "hdfs_datanode_namenode_log" for r in result.records)


def test_hdfs_sample_lines_get_info_severity_not_unknown(tmp_path):
    result = _ingest(tmp_path, "HDFS.log", _HDFS_SAMPLE_1 + _HDFS_SAMPLE_2)
    assert [r.severity.value for r in result.records] == ["INFO"] * 5


def test_hdfs_timestamp_parses_to_the_correct_full_year_month_day(tmp_path):
    result = _ingest(tmp_path, "HDFS.log", _HDFS_SAMPLE_1)
    ts = result.records[0].timestamp
    assert ts is not None
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (
        2008, 11, 9, 20, 35, 18,
    )


def test_hdfs_second_sample_timestamp_also_parses_correctly(tmp_path):
    result = _ingest(tmp_path, "HDFS.log", _HDFS_SAMPLE_2)
    ts = result.records[0].timestamp
    assert ts is not None
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (
        2008, 11, 11, 8, 21, 9,
    )


def test_hdfs_logger_component_with_dollar_sign_inner_class_is_captured(tmp_path):
    # dfs.DataNode$DataXceiver -- the "$" is a literal Java inner-class
    # separator, not a regex metacharacter here; confirms it isn't
    # accidentally mangled or truncated.
    result = _ingest(tmp_path, "HDFS.log", _HDFS_SAMPLE_1)
    assert result.records[0].logger == "dfs.DataNode$DataXceiver"
    assert result.records[1].logger == "dfs.FSNamesystem"
    assert result.records[2].logger == "dfs.DataNode$PacketResponder"


def test_hdfs_message_with_embedded_colons_is_not_truncated(tmp_path):
    result = _ingest(tmp_path, "HDFS.log", _HDFS_SAMPLE_1)
    assert result.records[0].message == (
        "Receiving block blk_-1608999687919862906 src: /10.250.19.102:54106 "
        "dest: /10.250.19.102:50010"
    )


def test_hdfs_pid_field_of_varying_length_is_captured(tmp_path):
    # Real PIDs observed range from 2 digits ("35") to 5 digits ("24259").
    result = _ingest(tmp_path, "HDFS.log", _HDFS_SAMPLE_1 + _HDFS_SAMPLE_2)
    raw_pids = [r.raw_line.split()[2] for r in result.records]
    assert raw_pids == ["143", "35", "143", "26", "24259"]


def test_hdfs_severity_counts_tally_correctly(tmp_path):
    result = _ingest(tmp_path, "HDFS.log", _HDFS_SAMPLE_1 + _HDFS_SAMPLE_2)
    assert result.severity_counts == {"INFO": 5}


# ==== Mesos-style variant, no timestamp/pid prefix (US-69 follow-up,
# 2026-08-31) ====
#
# Gal: "Please open another bug to support in severity in HDFS
# datanode_mesos files" -- followed by one real, pasted line from a
# Mesos-orchestrated HDFS DataNode deployment. Confirmed against the
# real code before this fix existed: this exact line fell through to
# format="unrecognized"/severity=UNKNOWN (ran it through ingest_file()
# directly). Root cause: the plain YARN/on-host samples above always
# start with a "YYMMDD HHMMSS PID" prefix before the level -- this
# Mesos-captured line has no such prefix at all, just LEVEL logger:
# message. The fix makes that whole prefix optional (both present or
# both absent) rather than adding a second near-duplicate format --
# see _vendored_parsers.py's own updated comment for the full writeup.

# Real line, verbatim, pasted by Gal (2026-08-31).
_HDFS_MESOS_SAMPLE = (
    "INFO org.apache.hadoop.hdfs.server.datanode.fsdataset.impl."
    "FsDatasetAsyncDiskService: Scheduling blk_1074178951_438127 file "
    "/opt/hdfs/data/current/BP-108841162-10.10.34.11-1440074360971/current/"
    "finalized/subdir6/subdir171/blk_1074178951 for deletion\n"
)


def test_hdfs_mesos_style_line_with_no_timestamp_prefix_is_matched_not_unrecognized(tmp_path):
    result = _ingest(tmp_path, "datanode_mesos.log", _HDFS_MESOS_SAMPLE)
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "hdfs_datanode_namenode_log"


def test_hdfs_mesos_style_line_gets_info_severity_not_unknown(tmp_path):
    result = _ingest(tmp_path, "datanode_mesos.log", _HDFS_MESOS_SAMPLE)
    assert result.records[0].severity.value == "INFO"


def test_hdfs_mesos_style_line_logger_and_message_are_captured_correctly(tmp_path):
    result = _ingest(tmp_path, "datanode_mesos.log", _HDFS_MESOS_SAMPLE)
    record = result.records[0]
    assert record.logger == "org.apache.hadoop.hdfs.server.datanode.fsdataset.impl.FsDatasetAsyncDiskService"
    assert record.message == (
        "Scheduling blk_1074178951_438127 file "
        "/opt/hdfs/data/current/BP-108841162-10.10.34.11-1440074360971/current/"
        "finalized/subdir6/subdir171/blk_1074178951 for deletion"
    )


def test_hdfs_mesos_style_line_has_no_real_timestamp_and_falls_back_safely(tmp_path):
    # No "YYMMDD HHMMSS" prefix at all in this line -- confirms the
    # existing timestamp_fallback mechanism (normalizer.py) kicks in
    # safely instead of crashing or leaving timestamp unset, same as
    # every other no-timestamp format in this project.
    result = _ingest(tmp_path, "datanode_mesos.log", _HDFS_MESOS_SAMPLE)
    record = result.records[0]
    assert record.timestamp is not None
    assert "timestamp_fallback" in (record.tags or [])


def test_hdfs_prefixed_and_mesos_style_lines_coexist_in_the_same_file(tmp_path):
    # Real regression guard for the "prefix is optional as a unit" fix:
    # mixing an original (prefixed) sample line with the new (prefix-
    # less) Mesos line in the same file must match BOTH correctly, with
    # BOTH format names still equal and only the prefixed one getting a
    # real parsed timestamp.
    result = _ingest(tmp_path, "mixed.log", _HDFS_SAMPLE_1 + _HDFS_MESOS_SAMPLE)
    assert len(result.records) == 4
    assert all(r.format == "hdfs_datanode_namenode_log" for r in result.records)
    assert all(r.severity.value == "INFO" for r in result.records)

    prefixed, mesos = result.records[0], result.records[3]
    assert "timestamp_fallback" not in (prefixed.tags or [])
    assert prefixed.timestamp.year == 2008
    assert "timestamp_fallback" in (mesos.tags or [])


# ==== HDFS V2, log4j-default timestamp, no [thread] bracket (US-69
# follow-up, 2026-08-31) ====
#
# Gal pasted two much larger real excerpts, "HDFS V2 sample" (including a
# classic Hadoop daemon STARTUP_MSG banner) and "another sample from the
# same log file" (many real "Deleted <bp> <blk> file <path>" lines) --
# same DataNode/logger family as the Mesos-style sample above, but a
# THIRD distinct timestamp shape ("YYYY-MM-DD HH:MM:SS,mmm", no PID).
# This is the new "hdfs_v2_log4j_style_no_thread" format -- see
# _vendored_parsers.py's own comment for why it's a separate format
# rather than a further optional branch on hdfs_datanode_namenode_log
# (collision with the earlier, generic skybox_timestamp_msg catch-all).

# Real lines, verbatim, from Gal's "HDFS V2 sample" paste (2026-08-31),
# including the full classic Hadoop daemon startup banner.
_HDFS_V2_STARTUP_BANNER = (
    "2015-12-03 14:37:47,611 INFO org.apache.hadoop.hdfs.server.datanode.DataNode: STARTUP_MSG: \n"
    "/************************************************************\n"
    "STARTUP_MSG: Starting DataNode\n"
    "STARTUP_MSG:   host = mesos-master-1/10.10.34.11\n"
    "STARTUP_MSG:   args = []\n"
    "STARTUP_MSG:   version = 2.7.1\n"
    "STARTUP_MSG:   build = https://git-wip-us.apache.org/repos/asf/hadoop.git -r "
    "15ecc87ccf4a0228f35af08fc56de536e6ce657a; compiled by 'jenkins' on 2015-06-29T06:04Z\n"
    "STARTUP_MSG:   java = 1.7.0_79\n"
    "************************************************************/\n"
)
_HDFS_V2_STARTUP_TAIL = (
    "2015-12-03 14:37:47,618 INFO org.apache.hadoop.hdfs.server.datanode.DataNode: "
    "registered UNIX signal handlers for [TERM, HUP, INT]\n"
    "2015-12-03 14:37:49,678 INFO org.apache.hadoop.hdfs.server.common.Storage: "
    "Lock on /opt/hdfs/data/in_use.lock acquired by nodename 15353@mesos-master-1\n"
)

# Real lines, verbatim, from Gal's "another sample from the same log
# file" paste (2026-08-31).
_HDFS_V2_DELETED_SAMPLE = (
    "2016-10-06 19:12:21,009 INFO org.apache.hadoop.hdfs.server.datanode.fsdataset.impl."
    "FsDatasetAsyncDiskService: Deleted BP-108841162-10.10.34.11-1440074360971 "
    "blk_1075164904_1424080 file /opt/hdfs/data/current/"
    "BP-108841162-10.10.34.11-1440074360971/current/finalized/subdir21/subdir182/"
    "blk_1075164904\n"
    "2016-10-06 19:12:21,010 INFO org.apache.hadoop.hdfs.server.datanode.fsdataset.impl."
    "FsDatasetAsyncDiskService: Deleted BP-108841162-10.10.34.11-1440074360971 "
    "blk_1075164905_1424081 file /opt/hdfs/data/current/"
    "BP-108841162-10.10.34.11-1440074360971/current/finalized/subdir21/subdir182/"
    "blk_1075164905\n"
)


def test_hdfs_v2_deleted_sample_lines_are_matched_not_unrecognized(tmp_path):
    result = _ingest(tmp_path, "HDFS_v2.log", _HDFS_V2_DELETED_SAMPLE)
    assert not result.error
    assert len(result.records) == 2
    assert all(r.format == "hdfs_v2_log4j_style_no_thread" for r in result.records)
    assert all(r.severity.value == "INFO" for r in result.records)


def test_hdfs_v2_deleted_sample_logger_and_message_are_captured_correctly(tmp_path):
    result = _ingest(tmp_path, "HDFS_v2.log", _HDFS_V2_DELETED_SAMPLE)
    record = result.records[0]
    assert record.logger == "org.apache.hadoop.hdfs.server.datanode.fsdataset.impl.FsDatasetAsyncDiskService"
    assert record.message == (
        "Deleted BP-108841162-10.10.34.11-1440074360971 blk_1075164904_1424080 file "
        "/opt/hdfs/data/current/BP-108841162-10.10.34.11-1440074360971/current/finalized/"
        "subdir21/subdir182/blk_1075164904"
    )


def test_hdfs_v2_deleted_sample_timestamp_parses_to_the_correct_full_date(tmp_path):
    result = _ingest(tmp_path, "HDFS_v2.log", _HDFS_V2_DELETED_SAMPLE)
    ts = result.records[0].timestamp
    assert ts is not None
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (
        2016, 10, 6, 19, 12, 21,
    )
    assert "timestamp_fallback" not in (result.records[0].tags or [])


def test_hdfs_v2_startup_banner_folds_into_one_multiline_record_not_several_bogus_ones(tmp_path):
    # Real regression guard for parser_layer.py's new STARTUP_MSG/banner
    # continuation patterns: without them, this whole block used to
    # fragment into 9 separate standalone "unrecognized"/UNKNOWN records
    # (the header line + each of the 8 body/delimiter lines) -- confirmed
    # against the real code before writing the fix.
    result = _ingest(tmp_path, "HDFS_v2.log", _HDFS_V2_STARTUP_BANNER)
    assert not result.error
    assert len(result.records) == 1
    record = result.records[0]
    assert record.format == "hdfs_v2_log4j_style_no_thread"
    assert record.severity.value == "INFO"
    assert "multiline" in (record.tags or [])
    assert "STARTUP_MSG: Starting DataNode" in (record.stack_trace or "")
    assert "host = mesos-master-1/10.10.34.11" in (record.stack_trace or "")


def test_hdfs_v2_startup_banner_and_following_lines_are_all_correctly_separated(tmp_path):
    # The banner's closing "************/" line must not accidentally
    # continue swallowing whatever comes after it -- the next two real
    # header lines must each become their own correctly-matched record.
    result = _ingest(tmp_path, "HDFS_v2.log", _HDFS_V2_STARTUP_BANNER + _HDFS_V2_STARTUP_TAIL)
    assert len(result.records) == 3
    assert all(r.format == "hdfs_v2_log4j_style_no_thread" for r in result.records)
    assert all(r.severity.value == "INFO" for r in result.records)
    assert result.records[1].message == "registered UNIX signal handlers for [TERM, HUP, INT]"
    assert result.records[2].message == (
        "Lock on /opt/hdfs/data/in_use.lock acquired by nodename 15353@mesos-master-1"
    )


def test_hdfs_v2_and_mesos_style_and_prefixed_lines_all_coexist(tmp_path):
    # Real regression guard: all three real prefix shapes collected for
    # this one underlying HDFS DataNode/NameNode log family (YYMMDD+pid,
    # ISO-with-millis no pid, and no prefix at all) must each match
    # correctly, with no cross-collision, when mixed in the same file.
    result = _ingest(
        tmp_path, "mixed_hdfs.log",
        _HDFS_SAMPLE_1 + _HDFS_V2_DELETED_SAMPLE + _HDFS_MESOS_SAMPLE,
    )
    assert len(result.records) == 6
    formats = [r.format for r in result.records]
    assert formats == [
        "hdfs_datanode_namenode_log", "hdfs_datanode_namenode_log", "hdfs_datanode_namenode_log",
        "hdfs_v2_log4j_style_no_thread", "hdfs_v2_log4j_style_no_thread",
        "hdfs_datanode_namenode_log",
    ]
    assert all(r.severity.value == "INFO" for r in result.records)


# ==== End-to-end: an HDFS record must be findable via the UI, not just parsed ====

def test_hdfs_record_is_findable_via_severity_filter(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    path = tmp_path / "HDFS.log"
    path.write_text(_HDFS_SAMPLE_1 + _HDFS_SAMPLE_2, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() == 5, timeout=15000)

    assert explorer.results_table.rowCount() == 5

    for sev, checkbox in explorer._severity_checks.items():
        checkbox.setChecked(sev == "INFO")
    assert explorer.results_table.rowCount() == 5
