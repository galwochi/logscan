"""Compiles a query-language AST (US-08) into a SQL boolean expression against
US-07's `log_records` / `log_records_fts` tables.

Why compile to raw SQL rather than layering on LogStore.search(): search()
only ANDs together a fixed set of equality filters plus one FTS text query --
it has no way to express OR or NOT across arbitrary combinations of fields
and free text (e.g. `severity:ERROR OR severity:FATAL`, or `error NOT
timeout`). Compiling straight to SQL lets every Field/Text leaf become a
uniform boolean predicate that AND/OR/NOT can combine at any nesting depth:

  - Field predicates become plain column comparisons (`lr.severity = ?`).
  - Text predicates become a rowid membership subquery against the FTS5
    table (`lr.rowid IN (SELECT rowid FROM log_records_fts WHERE ... MATCH ?)`),
    which composes with AND/OR/NOT exactly like any other boolean predicate --
    something a single top-level `... MATCH ?` clause cannot do once other
    non-FTS conditions are mixed in via OR/NOT.
"""

from datetime import datetime, timezone

from .ast_nodes import And, Field, FieldIn, Not, Or, Text
from .errors import QueryError

__all__ = ["compile_ast"]

_FTS_SPECIAL = set('"*^')


def _parse_time_value(field_name: str, value: str) -> str:
    text = value
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            text = text + "T00:00:00+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except ValueError:
        raise QueryError(
            f"Couldn't parse {field_name}:{value!r} as a date/time. "
            f"Use YYYY-MM-DD or full ISO 8601, e.g. {field_name}:2026-06-15 "
            f"or {field_name}:2026-06-15T14:30:00Z."
        )


# US-54 (2026-08-23), per Gal: "please open a bug on search query that
# returns 0 while there are matching severity in results." Real,
# confirmed root cause -- traced via his real logscan.log evidence, not
# guessed: explorer_view.py's `_row_from_record()` displays "N/A" in the
# Explorer table's Severity column for any record tagged "reference_file"
# (a file like abnormal_label.txt where every line failed to match any
# log format -- see that view's own comment). That "N/A" is a DISPLAY-
# ONLY label, though -- the record's real, underlying `severity` column
# value for those rows is UNKNOWN, same as any other unclassifiable
# line. So a query for `severity:N/A`, typed by copying exactly what the
# table shows (a completely reasonable thing to expect works), compiled
# to `lr.severity = 'N/A'` -- which can never match any real row, since
# no record's actual severity value is ever the literal string "N/A".
# Gal's own evidence log shows this exactly: `severity:N/A OR
# severity:unknown` returned real matches (the "OR unknown" half doing
# all the work), while bare `severity:N/A` alone returned 0 total
# matches, every time.
#
# Fixed by teaching the compiler that "N/A" isn't a real severity value
# to look up in the severity column at all -- it means "the rows the UI
# itself labels N/A", i.e. rows tagged reference_file. Deliberately NOT
# the same as `severity:unknown`: UNKNOWN also covers real, parseable
# log lines whose severity just couldn't be classified (e.g. HPC.log's
# bare temperature readings, per US-11's normalizer.py work) -- reusing
# `severity:unknown` for N/A would over-match every one of those too,
# not just the non-log reference-file rows the "N/A" label actually
# means. `json_each()` on the tags column mirrors the same technique
# `store.py`'s `retag_source_as_reference_file()` already uses for exact
# tag membership, so this isn't a new pattern for this codebase.
#
# UPDATE 2026-08-24 (v4.9.73, per Gal's real logscan.log: `search:
# 2000/22650 matches in 4.126s`, growing to 7.727s as his live conn.log
# import grew the table further -- his own default Log Explorer view,
# `severity:n/a or severity:unknown`). Root cause: `EXISTS(json_each(...))`
# can never use an index -- there is no way to index a JSON array column
# for membership tests -- and OR'd against the indexed `severity:unknown`
# half, SQLite's OR optimization can't combine one indexed + one
# un-indexable predicate into a rowid union, so the un-indexable half
# poisons the whole WHERE clause into a full table scan (`SCAN lr`)
# regardless of how selective the indexed half alone would have been.
# Fixed by mirroring the tags JSON array with a real, indexed
# `is_reference_file` column on `log_records`, kept in sync at write time
# -- see `_vendored_storage/store.py`'s `_insert_row()`/
# `retag_source_as_reference_file()` and `_vendored_storage/schema.py`'s
# `ensure_reference_file_index()` (which also covers the backfill needed
# for rows written before this column existed, and the narrow,
# self-correcting window that backfill leaves -- see that function's own
# docstring). `lr.is_reference_file = 1` is a plain, indexed equality
# comparison, so now BOTH halves of the `severity:N/A or
# severity:unknown` OR are index-eligible and SQLite's OR optimization
# applies -- no more full table scan.
_REFERENCE_FILE_TAG_SQL = "lr.is_reference_file = 1"


def _compile_field(node: Field):
    name, value = node.name, node.value
    if name == "severity":
        if value.strip().upper() == "N/A":
            return _REFERENCE_FILE_TAG_SQL, []
        return "lr.severity = ?", [value.upper()]
    if name == "source":
        return "lr.source = ?", [value]
    if name == "format":
        return "lr.format = ?", [value]
    if name == "logger":
        return "lr.logger = ?", [value]
    if name in ("since", "after"):
        return "lr.timestamp >= ?", [_parse_time_value(name, value)]
    if name in ("until", "before"):
        return "lr.timestamp <= ?", [_parse_time_value(name, value)]
    # Unreachable in practice -- parser.py already validates field names against the
    # same allow-list -- but fail loudly rather than silently mis-compiling if it ever is.
    raise QueryError(f"Unknown field {name!r} (this should have been caught while parsing).")


def _compile_field_in(node: FieldIn):
    """US-23 AC1: field:(A,B,C) compiles to a single SQL IN(...) clause --
    equivalent to (field:A OR field:B OR field:C) but one predicate, not a
    chain of ORs, mirroring _compile_field()'s exact-match columns."""
    name, values = node.name, node.values
    if name == "severity":
        # Same "N/A" special case as _compile_field() above, extended to
        # the field:(A,B,C) form -- e.g. severity:(N/A,ERROR) -- by
        # splitting N/A out into its own tag predicate and OR-ing it
        # alongside a plain IN(...) for whatever real severity values
        # remain, rather than folding it into the IN(...) list where it
        # could never match (see _REFERENCE_FILE_TAG_SQL's comment).
        real_values = [v for v in values if v.strip().upper() != "N/A"]
        na_present = len(real_values) != len(values)
        parts, params = [], []
        if real_values:
            placeholders = ", ".join("?" for _ in real_values)
            parts.append(f"lr.severity IN ({placeholders})")
            params.extend(v.upper() for v in real_values)
        if na_present:
            parts.append(_REFERENCE_FILE_TAG_SQL)
        return f"({' OR '.join(parts)})", params
    placeholders = ", ".join("?" for _ in values)
    if name == "source":
        return f"lr.source IN ({placeholders})", list(values)
    if name == "format":
        return f"lr.format IN ({placeholders})", list(values)
    if name == "logger":
        return f"lr.logger IN ({placeholders})", list(values)
    if name in ("since", "after", "until", "before"):
        # A time-range field is a >=/<= comparison, not an equality match --
        # "one of these times" isn't a meaningful range, so this is rejected
        # loudly rather than silently compiled to something misleading (e.g.
        # matching only the FIRST value and ignoring the rest).
        raise QueryError(
            f"{name}:(...) isn't supported -- {name} takes a single date/time "
            f"value, e.g. {name}:2026-06-15, not a list."
        )
    # Unreachable in practice -- parser.py already validates field names against the
    # same allow-list -- but fail loudly rather than silently mis-compiling if it ever is.
    raise QueryError(f"Unknown field {name!r} (this should have been caught while parsing).")


def _escape_fts(term: str) -> str:
    """FTS5's query syntax treats double-quotes/asterisks/carets specially; a bare
    user search term should be searched LITERALLY, not interpreted as FTS syntax. The
    simplest reliable way is to always wrap the term in double quotes (a phrase query),
    which searches it as literal text regardless of any special characters inside --
    doubling any embedded quotes per FTS5's own escaping rule."""
    return '"' + term.replace('"', '""') + '"'


def _compile_text(node: Text):
    fts_query = _escape_fts(node.value)
    return "lr.rowid IN (SELECT rowid FROM log_records_fts WHERE log_records_fts MATCH ?)", [fts_query]


def compile_ast(node):
    """Returns (sql_where_expr, params) for the given AST node."""
    if isinstance(node, And):
        l_sql, l_params = compile_ast(node.left)
        r_sql, r_params = compile_ast(node.right)
        return f"({l_sql} AND {r_sql})", l_params + r_params
    if isinstance(node, Or):
        l_sql, l_params = compile_ast(node.left)
        r_sql, r_params = compile_ast(node.right)
        return f"({l_sql} OR {r_sql})", l_params + r_params
    if isinstance(node, Not):
        sql, params = compile_ast(node.expr)
        return f"(NOT {sql})", params
    if isinstance(node, Field):
        return _compile_field(node)
    if isinstance(node, FieldIn):
        return _compile_field_in(node)
    if isinstance(node, Text):
        return _compile_text(node)
    raise QueryError(f"Internal error: unrecognized AST node {node!r}.")
