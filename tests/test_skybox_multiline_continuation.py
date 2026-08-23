"""Tests for the 2026-08-21 fix to parser_layer.py's multi-line
continuation grouping: a real Skybox `debug.log` DEBUG-level entry
("FCA Query for host: dataplex_dcfw-0. Flags: ...") was fragmenting its
own multi-line message into 9 bogus standalone "unrecognized" records
with severity UNKNOWN, instead of being recognized as one single DEBUG
log entry.

Real bug report, this time NOT about severity mapping being wrong --
Gal's screenshot showed Log Explorer rows for debug.log with messages
like "Applications groups:[]", "Not:false", "destSendToRanges: 1", each
showing severity UNKNOWN, and asked "I think we should know how to parse
correctly the severity of it. It looks simple IMO." Investigated by
asking for real raw excerpts of debug.log (not guessing from the
screenshot) -- Gal pasted several real, verbatim excerpts, which showed
this ISN'T a severity-mapping gap at all: these lines are fragments of a
larger multi-line Skybox log message whose real header line ALREADY
carries a real, correctly-parseable severity (DEBUG). The bug is purely
in the multi-line GROUPING, same class as US-39's Kryo serialization-
trace fix -- these fragments just have no learnable common shape the
way Kryo's did (arbitrary key:value pairs / free text, not a fixed
"Serialization trace:" header or "fieldName (Class)" pattern), which is
why the fix here is scoped to the skybox_trace FORMAT rather than a new
_CONTINUATION_PATTERNS regex. See parser_layer.py's own comment at the
fix for the full writeup, including two other real examples Gal
provided (a "Client request: ..." dump whose embedded userComment field
contained literal newlines of arbitrary free text, and a repeated bare
"Entity: id=NNNN;" list -- see the second test below for that one).
"""

from logscan_desktop_app._vendored_ingestion.parser_layer import group_into_records
from logscan_desktop_app._vendored_ingestion.normalizer import Normalizer
from logscan_desktop_app._vendored_ingestion.watcher import RawLineEvent

# Real content, copied verbatim from Gal's own debug.log paste (2026-08-21),
# a real Skybox access-analyzer "FCA Query" debug dump, preceded and
# followed by real, ordinary single-line DEBUG entries from the same file.
_REAL_FCA_QUERY_EXCERPT = """\
2020-01-16 14:33:10,884 DEBUG [skybox.telekom.intra CM_ID=4885 CR_ID=296078] {ChangeRequestCalculationWorker2: AccessAnalyzerThread6276} [com.skybox.view.accessanalyzer.NetworkRepresentingInterfaceCacheManager] (NetworkRepresentingInterfaceCacheManager.java:72) <boldov1andr724@127.0.0.1:DASHBOARD:1> Invalidating network 48940 due to changed ABI of interface 677966
2020-01-16 14:33:10,908 DEBUG [skybox.telekom.intra CM_ID=4885 CR_ID=296084] {ChangeRequestCalculationWorker4: AccessAnalyzerThread6274} [com.skybox.view.accessanalyzer.BigRoutersExplainCacheManager] (BigRoutersExplainCacheManager.java:36) <boldov1andr724@127.0.0.1:DASHBOARD:1> Calculating routing rules for big router: dataplex_dcfw-0
2020-01-16 14:33:10,911 DEBUG [skybox.telekom.intra CM_ID=4885 CR_ID=296084] {ChangeRequestCalculationWorker4: AccessAnalyzerThread6274} [com.skybox.view.accessanalyzer.AccessAnalyzerHelper] (AccessAnalyzerHelper.java:1830) <boldov1andr724@127.0.0.1:DASHBOARD:1> FOUND 1 TARGET ADDRESSES (original + translated)
2020-01-16 14:33:10,911 DEBUG [skybox.telekom.intra CM_ID=4885 CR_ID=296078] {ChangeRequestCalculationWorker2: AccessAnalyzerThread6276} [com.skybox.view.accessanalyzer.AccessAnalyzerHelper] (AccessAnalyzerHelper.java:1081) <boldov1andr724@127.0.0.1:DASHBOARD:1> FCA Query for host: dataplex_dcfw-0. Flags: isCalculateBlocked=true, isExplainViolations=true,
Source Entities: reth3.889(id:22108),
Use ranges (src): 172.28.150.72
Target Entities: reth1.321(id:21787),
Use ranges (dst): 172.28.131.3
Arrive at services: ServicesRange[(TCP: 1-65535-->1526)],
Applications:[]
Applications groups:[]
Not:false
destSendToRanges: 1
2020-01-16 14:33:10,911 DEBUG [skybox.telekom.intra CM_ID=4885 CR_ID=296085] {ChangeRequestCalculationWorker5: AccessAnalyzerThread6278} [com.skybox.view.accessanalyzer.NetworkRepresentingInterfaceCacheManager] (NetworkRepresentingInterfaceCacheManager.java:72) <boldov1andr724@127.0.0.1:DASHBOARD:1> Invalidating network 1124 due to changed ABI of interface 21582
2020-01-16 14:33:10,911 DEBUG [skybox.telekom.intra CM_ID=4885 CR_ID=296084] {ChangeRequestCalculationWorker4: AccessAnalyzerThread6274} [com.skybox.view.accessanalyzer.AccessAnalyzerHelper] (AccessAnalyzerHelper.java:1837) <boldov1andr724@127.0.0.1:DASHBOARD:1> TARGET ADDRESSES ARE: [172.28.131.3-172.28.131.3]
"""

# Real content, copied verbatim from a second real excerpt Gal pasted --
# a repeated bare "Entity: id=NNNN;" list with no other structure at all,
# a different real shape of the same general problem.
_REAL_ENTITY_LIST_EXCERPT = """\
2020-01-16 14:12:31,138 DEBUG [skybox.telekom.intra CM_ID=4884] {TicketCalculationWorker4} [com.skybox.view.logic.webservice.networkanalysis.FindNetworkEntitiesResultHelper] (CMNetworkEntitiesFinder.java:358) <farago1ilon718@127.0.0.1:DASHBOARD:1> Detected Source entities (not filtered), 16 items found:
2020-01-16 14:12:31,138 DEBUG [skybox.telekom.intra CM_ID=4884] {TicketCalculationWorker4} [com.skybox.view.logic.webservice.networkanalysis.FindNetworkEntitiesResultHelper] (CMNetworkEntitiesFinder.java:372) <farago1ilon718@127.0.0.1:DASHBOARD:1> Entity: id=57697;
Entity: id=37985;
Entity: id=37987;
Entity: id=2307;
2020-01-16 14:12:31,139 DEBUG [skybox.telekom.intra CM_ID=4884] {TicketCalculationWorker4} [com.skybox.view.logic.webservice.networkanalysis.FindNetworkEntitiesResultHelper] (CMNetworkEntitiesFinder.java:358) <farago1ilon718@127.0.0.1:DASHBOARD:1> Detected Target entities (not filtered), 15 items found:
"""


def _events_from_text(text: str):
    events = []
    for i, line in enumerate(text.splitlines(), start=1):
        events.append(
            RawLineEvent(
                source_id="src1",
                file_path="debug.log",
                line_number=i,
                byte_offset=0,
                raw_text=line,
                detected_at=0.0,
            )
        )
    return events


def test_fca_query_and_its_continuation_lines_group_into_one_record():
    events = _events_from_text(_REAL_FCA_QUERY_EXCERPT)
    records = list(group_into_records(events))

    query_records = [r for r in records if "FCA Query for host" in r.header_event.raw_text]
    assert len(query_records) == 1, "the FCA Query header line must produce exactly one logical record"
    query_record = query_records[0]

    assert query_record.is_multiline
    assert "Source Entities: reth3.889(id:22108)," in query_record.continuation_text
    assert "Use ranges (src): 172.28.150.72" in query_record.continuation_text
    assert "Target Entities: reth1.321(id:21787)," in query_record.continuation_text
    assert "Use ranges (dst): 172.28.131.3" in query_record.continuation_text
    assert "Arrive at services: ServicesRange[(TCP: 1-65535-->1526)]," in query_record.continuation_text
    assert "Applications groups:[]" in query_record.continuation_text
    assert "Not:false" in query_record.continuation_text
    assert "destSendToRanges: 1" in query_record.continuation_text


def test_no_bogus_standalone_records_for_the_fca_query_continuation_lines():
    """Before the fix, "Source Entities: ...", "Target Entities: ...",
    "Applications groups:[]", "Not:false" and "destSendToRanges: 1" each
    became their own standalone unrecognized record with severity
    UNKNOWN. None of them should appear as a header_event any more."""
    events = _events_from_text(_REAL_FCA_QUERY_EXCERPT)
    records = list(group_into_records(events))

    header_texts = [r.header_event.raw_text for r in records]
    assert "Applications groups:[]" not in header_texts
    assert "Not:false" not in header_texts
    assert "destSendToRanges: 1" not in header_texts
    assert "Use ranges (src): 172.28.150.72" not in header_texts

    # The ordinary single-line DEBUG entries either side are unaffected --
    # this fix must not merge unrelated real records together.
    assert any("Invalidating network 48940" in t for t in header_texts)
    assert any("TARGET ADDRESSES ARE:" in t for t in header_texts)


def test_fca_query_record_ends_up_with_severity_debug_not_unknown():
    """The actual end-to-end regression: once grouping is correct, the
    existing, untouched skybox_trace format + normalizer severity mapping
    (already correct for every other DEBUG line in this file) takes over
    automatically -- no format-specific severity code needed for this fix,
    since the real severity was always sitting right there on the header
    line the fragments should have been attached to all along."""
    events = _events_from_text(_REAL_FCA_QUERY_EXCERPT)
    normalizer = Normalizer()
    normalized = [normalizer.normalize(r) for r in group_into_records(events)]

    query_record = next(r for r in normalized if "FCA Query for host" in r.message)
    assert query_record.severity.value == "DEBUG"
    assert "destSendToRanges: 1" in query_record.stack_trace


def test_entity_id_list_continuation_lines_group_into_one_record():
    """Second real shape: a bare 'Entity: id=NNNN;' list, no key:value
    structure at all beyond the repeated literal 'Entity: id='."""
    events = _events_from_text(_REAL_ENTITY_LIST_EXCERPT)
    records = list(group_into_records(events))

    entity_records = [r for r in records if r.header_event.raw_text.rstrip().endswith("id=57697;")]
    assert len(entity_records) == 1
    entity_record = entity_records[0]

    assert entity_record.is_multiline
    assert "Entity: id=37985;" in entity_record.continuation_text
    assert "Entity: id=37987;" in entity_record.continuation_text
    assert "Entity: id=2307;" in entity_record.continuation_text

    header_texts = [r.header_event.raw_text for r in records]
    assert "Entity: id=37985;" not in header_texts
