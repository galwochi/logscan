"""Tests for US-69 (opened and resolved same day, 2026-08-30): full
coverage of every official HDFS_v1 log-message template against the
existing `hdfs_datanode_namenode_log` format (US-61, v4.9.87).

Gal asked: "Please open US to add support for more log formats of HDFS
logs," attaching `HDFS.log_templates.csv` -- the real, published Drain-
mined template list for the public LogHub HDFS_v1 dataset (29 distinct
message shapes, EventId -> EventTemplate, each `[*]` a masked variable
field). This is the same dataset US-61's own two pasted real excerpts
came from, but those two samples only evidenced 3 of the 29 templates
(E5/E11-shaped DataNode lines, plus one E22-shaped NameNode line).

Investigation (see claude/us-69-hdfs-log-full-template-coverage-notes.md
for the full writeup) found the existing `hdfs_datanode_namenode_log`
regex is deliberately GENERIC at the envelope level --
`^(?P<timestamp>\\d{6} \\d{6})\\s+(?P<pid>\\d+)\\s+(?P<level>INFO|WARN|...)\\s+
(?P<logger>\\S+):\\s*(?P<message>.*)$` -- it does not pattern-match the
message content at all, it just captures everything after "component: "
verbatim. So it was already structurally capable of matching all 29
templates, PROVIDED each one appears as a single line with this exact
envelope (timestamp/pid/level/component), which is true of every
template in this dataset (confirmed: no template implies a multi-line
stack trace or continuation the way Hadoop/YARN's log4j format does,
per US-39/US-60's own continuation-grouping fixes for THOSE formats).

Real evidence for these tests: one representative line PER official
template, built by filling each template's `[*]` placeholders with
plausible values (block IDs, IPs, ports) and a level/component pairing
consistent with this dataset's own real, documented shape (DataNode-side
templates get a `dfs.DataNode$...` component; NameNode-side "BLOCK*"
templates -- E22 through E28 -- get `dfs.FSNamesystem`, matching the one
real FSNamesystem line already evidenced in US-61's own second sample).
**Honest disclosure, same caveat class as `hpc_cluster_numbered_event`/
US-61's own original caveat:** these are synthetic lines derived from
the real, published Drain template list, not literal raw lines copied
from Gal's own HDFS.log file -- the templates CSV masks the real values,
so the exact block IDs/IPs/ports below are illustrative, not captured.
The envelope shape and the 3 previously-evidenced templates (E5/E11/E22)
ARE real, pasted verbatim in US-61's own test file
(test_hdfs_datanode_namenode_log_format.py) -- these new tests extend
confidence to the other 26 templates using the same envelope, not a new
envelope shape.

Which level each template carries is also not confirmed from Gal's own
data for most of these 26 (only E5/E11/E22's INFO level is real-evidenced) --
the WARN assignment for the exception/error-shaped templates
(E4/E7/E10/E12/E14/E17/E20) reflects publicly documented behavior of this
well-known research dataset, not a guess encoded in LogScan's own code:
severity for this format is derived ENTIRELY from the real `level` token
on the line (no message-content guessing anywhere in normalizer.py for
this format), so whatever real level a line actually carries is what
LogScan will show -- these tests confirm the mechanism works for a WARN
line just as well as an INFO one, not that any specific template is
always WARN in the wild.

Run with: python -m pytest tests/test_hdfs_log_official_drain_template_coverage.py -v
"""
import tempfile
import os

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app._vendored_ingestion._vendored_parsers import LOG_FORMATS

# The real, published EventId -> EventTemplate list from Gal's uploaded
# HDFS.log_templates.csv, verbatim (masked `[*]` placeholders as given).
OFFICIAL_TEMPLATES = {
    "E1": "[*]Adding an already existing block[*]",
    "E2": "[*]Verification succeeded for[*]",
    "E3": "[*]Served block[*]to[*]",
    "E4": "[*]Got exception while serving[*]to[*]",
    "E5": "[*]Receiving block[*]src:[*]dest:[*]",
    "E6": "[*]Received block[*]src:[*]dest:[*]of size[*]",
    "E7": "[*]writeBlock[*]received exception[*]",
    "E8": "[*]PacketResponder[*]for block[*]Interrupted[*]",
    "E9": "[*]Received block[*]of size[*]from[*]",
    "E10": "[*]PacketResponder[*]Exception[*]",
    "E11": "[*]PacketResponder[*]for block[*]terminating[*]",
    "E12": "[*]:Exception writing block[*]to mirror[*]",
    "E13": "[*]Receiving empty packet for block[*]",
    "E14": "[*]Exception in receiveBlock for block[*]",
    "E15": "[*]Changing block file offset of block[*]from[*]to[*]meta file offset to[*]",
    "E16": "[*]:Transmitted block[*]to[*]",
    "E17": "[*]:Failed to transfer[*]to[*]got[*]",
    "E18": "[*]Starting thread to transfer block[*]to[*]",
    "E19": "[*]Reopen Block[*]",
    "E20": "[*]Unexpected error trying to delete block[*]BlockInfo not found in volumeMap[*]",
    "E21": "[*]Deleting block[*]file[*]",
    "E22": "[*]BLOCK* NameSystem[*]allocateBlock:[*]",
    "E23": "[*]BLOCK* NameSystem[*]delete:[*]is added to invalidSet of[*]",
    "E24": "[*]BLOCK* Removing block[*]from neededReplications as it does not belong to any file[*]",
    "E25": "[*]BLOCK* ask[*]to replicate[*]to[*]",
    "E26": "[*]BLOCK* NameSystem[*]addStoredBlock: blockMap updated:[*]is added to[*]size[*]",
    "E27": "[*]BLOCK* NameSystem[*]addStoredBlock: Redundant addStoredBlock request received for[*]on[*]size[*]",
    "E28": "[*]BLOCK* NameSystem[*]addStoredBlock: addStoredBlock request received for[*]on[*]size[*]But it does not belong to any file[*]",
    "E29": "[*]PendingReplicationMonitor timed out block[*]",
}

# One representative message per template, `[*]` fields filled with
# plausible illustrative values (see module docstring's caveat).
_MESSAGES = {
    "E1": "Adding an already existing block blk_-1608999687919862906",
    "E2": "Verification succeeded for blk_-1608999687919862906",
    "E3": "Served block blk_-1608999687919862906 to /10.250.19.102",
    "E4": "10.250.19.102:50010:Got exception while serving blk_-1608999687919862906 "
          "to /10.250.19.102:",
    "E5": "Receiving block blk_-1608999687919862906 src: /10.250.19.102:54106 "
          "dest: /10.250.19.102:50010",
    "E6": "Received block blk_-1608999687919862906 src: /10.250.19.102:54106 "
          "dest: /10.250.19.102:50010 of size 91178",
    "E7": "writeBlock blk_-1608999687919862906 received exception "
          "java.io.IOException: Broken pipe",
    "E8": "PacketResponder 1 for block blk_-1608999687919862906 Interrupted.",
    "E9": "Received block blk_-1608999687919862906 of size 91178 from /10.250.19.102",
    "E10": "PacketResponder blk_-1608999687919862906 2 Exception java.io.EOFException",
    "E11": "PacketResponder 1 for block blk_-1608999687919862906 terminating",
    "E12": "10.250.19.102:50010:Exception writing block blk_-1608999687919862906 "
           "to mirror 10.250.19.103:50010",
    "E13": "Receiving empty packet for block blk_-1608999687919862906",
    "E14": "Exception in receiveBlock for block blk_-1608999687919862906 "
           "java.io.EOFException",
    "E15": "Changing block file offset of block blk_-1608999687919862906 from 0 to "
           "512 meta file offset to 7",
    "E16": "10.250.19.102:50010:Transmitted block blk_-1608999687919862906 "
           "to /10.250.19.103:50010",
    "E17": "10.250.19.102:50010:Failed to transfer blk_-1608999687919862906 "
           "to 10.250.19.103:50010 got java.io.IOException",
    "E18": "Starting thread to transfer block blk_-1608999687919862906 "
           "to 10.250.19.103:50010",
    "E19": "Reopen Block blk_-1608999687919862906",
    "E20": "Unexpected error trying to delete block blk_-1608999687919862906. "
           "BlockInfo not found in volumeMap.",
    "E21": "Deleting block blk_-1608999687919862906 file /data/blk_-1608999687919862906",
    "E22": "BLOCK* NameSystem.allocateBlock: /mnt/hadoop/mapred/system/job.jar. "
           "blk_-1608999687919862906",
    "E23": "BLOCK* NameSystem.delete: blk_-1608999687919862906 is added to "
           "invalidSet of 10.250.19.102:50010",
    "E24": "BLOCK* Removing block blk_-1608999687919862906 from neededReplications "
           "as it does not belong to any file.",
    "E25": "BLOCK* ask 10.250.19.102:50010 to replicate blk_-1608999687919862906 "
           "to datanode(s) 10.250.19.103:50010",
    "E26": "BLOCK* NameSystem.addStoredBlock: blockMap updated: 10.250.10.6:50010 "
           "is added to blk_-1608999687919862906 size 91178",
    "E27": "BLOCK* NameSystem.addStoredBlock: Redundant addStoredBlock request "
           "received for blk_-1608999687919862906 on 10.250.10.6:50010 size 91178",
    "E28": "BLOCK* NameSystem.addStoredBlock: addStoredBlock request received for "
           "blk_-1608999687919862906 on 10.250.10.6:50010 size 91178 But it does "
           "not belong to any file.",
    "E29": "PendingReplicationMonitor timed out block blk_-1608999687919862906",
}

# DataNode-side templates get a real DataNode inner-class component name;
# NameNode-side "BLOCK*" templates (E22-E28) get dfs.FSNamesystem -- E29
# (PendingReplicationMonitor) is also a NameNode-side component, distinct
# from FSNamesystem itself.
_COMPONENTS = {
    "E1": "dfs.DataNode$BlockReceiver",
    "E2": "dfs.DataNode$BlockPoolSliceScanner",
    "E3": "dfs.DataNode$DataXceiver",
    "E4": "dfs.DataNode$DataXceiver",
    "E5": "dfs.DataNode$DataXceiver",
    "E6": "dfs.DataNode$DataXceiver",
    "E7": "dfs.DataNode$DataXceiver",
    "E8": "dfs.DataNode$PacketResponder",
    "E9": "dfs.DataNode$BlockReceiver",
    "E10": "dfs.DataNode$PacketResponder",
    "E11": "dfs.DataNode$PacketResponder",
    "E12": "dfs.DataNode$DataXceiver",
    "E13": "dfs.DataNode$BlockReceiver",
    "E14": "dfs.DataNode$DataXceiver",
    "E15": "dfs.DataNode$BlockReceiver",
    "E16": "dfs.DataNode$DataTransfer",
    "E17": "dfs.DataNode$DataTransfer",
    "E18": "dfs.DataNode$DataTransfer",
    "E19": "dfs.FSDataset",
    "E20": "dfs.FSDataset",
    "E21": "dfs.FSDataset",
    "E22": "dfs.FSNamesystem",
    "E23": "dfs.FSNamesystem",
    "E24": "dfs.FSNamesystem",
    "E25": "dfs.FSNamesystem",
    "E26": "dfs.FSNamesystem",
    "E27": "dfs.FSNamesystem",
    "E28": "dfs.FSNamesystem",
    "E29": "dfs.PendingReplicationBlocks$PendingReplicationMonitor",
}

# Exception/error-shaped templates -- documented (not Gal-evidenced) as
# WARN in the public HDFS_v1 dataset; every other template is INFO, the
# only level directly evidenced in US-61's own real pasted samples.
_WARN_TEMPLATES = {"E4", "E7", "E10", "E12", "E14", "E17", "E20"}


def _line_for(event_id: str) -> str:
    level = "WARN" if event_id in _WARN_TEMPLATES else "INFO"
    return f"081109 203518 143 {level} {_COMPONENTS[event_id]}: {_MESSAGES[event_id]}"


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


def test_all_29_official_templates_are_present_and_masked():
    # Guards the fixture itself against a copy/paste slip against the
    # real uploaded CSV -- 29 EventIds, every value still carrying at
    # least one masked "[*]" field, exactly as the real file has it.
    assert len(OFFICIAL_TEMPLATES) == 29
    for event_id, template in OFFICIAL_TEMPLATES.items():
        assert "[*]" in template, f"{event_id} template unexpectedly has no mask"
        assert event_id in _MESSAGES, f"{event_id} missing a representative message"


@pytest.mark.parametrize("event_id", sorted(OFFICIAL_TEMPLATES, key=lambda e: int(e[1:])))
def test_each_official_template_matches_hdfs_format_not_unrecognized(tmp_path, event_id):
    result = _ingest(tmp_path, "HDFS.log", _line_for(event_id) + "\n")
    assert len(result.records) == 1
    record = result.records[0]
    assert record.format == "hdfs_datanode_namenode_log", (
        f"{event_id} ({OFFICIAL_TEMPLATES[event_id]!r}) did not match the "
        f"hdfs_datanode_namenode_log format -- got {record.format!r}"
    )


@pytest.mark.parametrize("event_id", sorted(OFFICIAL_TEMPLATES, key=lambda e: int(e[1:])))
def test_each_official_template_gets_a_real_severity_not_unknown(tmp_path, event_id):
    result = _ingest(tmp_path, "HDFS.log", _line_for(event_id) + "\n")
    expected = "WARN" if event_id in _WARN_TEMPLATES else "INFO"
    assert result.records[0].severity.value == expected


def test_all_29_templates_together_produce_zero_unrecognized_records(tmp_path):
    # The real end-to-end confirmation: one file containing all 29
    # official message shapes back to back, run through the exact same
    # ingest_file() pipeline Add Logs uses.
    content = "\n".join(_line_for(e) for e in OFFICIAL_TEMPLATES) + "\n"
    result = _ingest(tmp_path, "HDFS.log", content)
    assert len(result.records) == 29
    formats = {r.format for r in result.records}
    assert formats == {"hdfs_datanode_namenode_log"}
    severities = {r.severity.value for r in result.records}
    assert "UNKNOWN" not in severities
    assert severities == {"INFO", "WARN"}


def test_block_star_namenode_templates_use_fsnamesystem_component(tmp_path):
    # E22-E28 (the "BLOCK*"-prefixed NameNode/FSNamesystem messages) were
    # only evidenced for E22/E26 in US-61's own real pasted samples --
    # this locks in the other 5 (E23/E24/E25/E27/E28) too.
    block_star_ids = ["E22", "E23", "E24", "E25", "E26", "E27", "E28"]
    content = "\n".join(_line_for(e) for e in block_star_ids) + "\n"
    result = _ingest(tmp_path, "HDFS.log", content)
    assert len(result.records) == 7
    for record in result.records:
        assert record.logger == "dfs.FSNamesystem"
        assert record.format == "hdfs_datanode_namenode_log"
        assert record.severity.value == "INFO"


def test_exception_shaped_templates_get_warn_via_the_real_level_token(tmp_path):
    # E4/E7/E10/E12/E14/E17/E20 all describe an exception/error condition
    # in their message text, but severity for this format never guesses
    # from that text -- it comes only from the real `level` token on the
    # line. This confirms the mechanism holds for every one of these 7
    # exception-shaped templates, not just the 2 originally evidenced
    # samples (neither of which contained an exception line at all).
    content = "\n".join(_line_for(e) for e in sorted(_WARN_TEMPLATES)) + "\n"
    result = _ingest(tmp_path, "HDFS.log", content)
    assert len(result.records) == len(_WARN_TEMPLATES)
    assert all(r.severity.value == "WARN" for r in result.records)
    assert all(r.format == "hdfs_datanode_namenode_log" for r in result.records)


def test_no_official_template_collides_with_a_different_named_format(tmp_path):
    # Defensive collision guard, same discipline as every other format
    # in this project (e.g. the US-68 dhcp/weird.log fix) -- confirms
    # none of these 29 synthetic lines is silently claimed by some OTHER
    # LOG_FORMATS pattern ahead of hdfs_datanode_namenode_log in the list.
    for event_id in OFFICIAL_TEMPLATES:
        result = _ingest(tmp_path, f"HDFS_{event_id}.log", _line_for(event_id) + "\n")
        assert result.records[0].format == "hdfs_datanode_namenode_log", event_id


# ==== Non-log HDFS_v1 artifacts: confirmed already handled correctly ====

def test_two_column_block_label_csv_data_rows_now_get_a_real_severity_not_reference_file(tmp_path):
    # Superseded 2026-08-31 (US-69 follow-up): this test originally
    # asserted anomaly_label.csv's data rows were tagged "reference_file"
    # (all-or-nothing unrecognized, per US-25) -- correct at the time,
    # but Gal later reported "all anomaly_label.csv is wrongly parsed
    # with unknown severity" and asked for a real severity instead of
    # UNKNOWN/N/A ("we need to find a way to add severity value thats
    # isn't unknown or n/a"). Per his own explicit choices (asked
    # directly, not assumed): derive it from real data, Anomaly -> WARN.
    # The new `hdfs_block_anomaly_label` format (parsers.py) now matches
    # the two real `blk_<id>,<Normal|Anomaly>` data rows directly, so
    # they're no longer "unrecognized" at all -- see
    # test_hdfs_block_anomaly_label_format.py for the dedicated coverage
    # of that new format's match/severity/message-reconstruction
    # behavior. This test now instead confirms the INTENDED, DIFFERENT
    # outcome: the header line (still no `blk_...` shape) stays
    # unrecognized, but because the file is no longer 100% unrecognized
    # (US-25's own all-or-nothing rule), NONE of its 3 lines get the
    # reference_file tag any more -- a real, deliberate behavior change,
    # not a regression.
    content = (
        "BlockId,Label\n"
        "blk_-1608999687919862906,Normal\n"
        "blk_-3544583377289625738,Anomaly\n"
    )
    result = _ingest(tmp_path, "anomaly_label.csv", content)
    assert len(result.records) == 3  # header line + 2 data rows
    header, normal_row, anomaly_row = result.records

    assert header.format == "unrecognized"
    assert normal_row.format == "hdfs_block_anomaly_label"
    assert anomaly_row.format == "hdfs_block_anomaly_label"

    # All-or-nothing US-25 heuristic: since not EVERY record is
    # unrecognized any more, none of them (including the header) get
    # the reference_file tag -- this file is now correctly understood
    # as real (if unusual) log data, not a reference/label artifact.
    assert all("reference_file" not in (r.tags or []) for r in result.records)

    assert normal_row.severity.value == "INFO"
    assert anomaly_row.severity.value == "WARN"


def test_block_session_feature_csv_is_also_tagged_reference_file(tmp_path):
    # The pasted block-level event-sequence/feature CSV Gal also shared
    # (BlockId,Label,Type,Features,TimeInterval,Latency) -- a derived
    # analytics artifact from the same public dataset, not raw log
    # lines. Six columns (not the two `csv_bundle_ingest.py` requires,
    # and not headed "vendor"/"message"), no timestamp anywhere -- falls
    # straight through to ordinary text ingestion and correctly tags as
    # reference_file, same as anomaly_label.csv above.
    content = (
        "BlockId,Label,Type,Features,TimeInterval,Latency\n"
        'blk_-1608999687919862906,Success,,"[E5,E22,E5]","[0.0, 1.0, 0.0]",3802\n'
    )
    result = _ingest(tmp_path, "HDFS_event_traces.csv", content)
    assert len(result.records) == 2  # header line + 1 data row
    assert all(r.format == "unrecognized" for r in result.records)
    assert all("reference_file" in (r.tags or []) for r in result.records)
