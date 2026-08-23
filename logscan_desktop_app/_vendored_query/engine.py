"""QueryEngine (US-08): the public entry point -- parses a LogScan query string,
compiles it to SQL, and runs it against a US-07 LogStore.

    from logscan_storage import LogStore
    from logscan_query import QueryEngine

    store = LogStore("logscan.db")
    engine = QueryEngine(store)
    results = engine.search('severity:ERROR AND source:app.log AND NOT "connection reset"')

Deliberately takes a LogStore instance rather than a bare sqlite3 connection --
this keeps the query language honest about depending on US-07's schema (it
reads `store.connection`, US-07's public escape hatch for exactly this kind
of ad-hoc SQL) without re-implementing or duplicating any of LogStore's own
setup/connection logic.
"""

from typing import List, Optional

from logscan_desktop_app._vendored_storage.store import row_to_dict

from .compiler import compile_ast
from .errors import QueryError
from .parser import parse

__all__ = ["QueryEngine", "QueryError"]


class QueryEngine:
    def __init__(self, store):
        self.store = store

    def search(self, query_text: str, limit: int = 50) -> List[dict]:
        """Raises QueryError on anything invalid -- per AC3, an invalid query is never
        silently treated as "no results"."""
        ast = parse(query_text)
        where_sql, params = compile_ast(ast)
        sql = f"SELECT lr.* FROM log_records lr WHERE {where_sql} ORDER BY lr.ingested_at DESC LIMIT ?"
        rows = self.store.connection.execute(sql, params + [limit]).fetchall()
        return [row_to_dict(r) for r in rows]

    def explain(self, query_text: str) -> str:
        """Returns the compiled SQL WHERE clause for a query, for debugging/docs --
        never executes it. Still raises QueryError on invalid input."""
        ast = parse(query_text)
        where_sql, _ = compile_ast(ast)
        return where_sql
