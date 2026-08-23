"""Vendored, byte-for-byte copy of US-08's Query Language package
(`logscan_query`), as read from its own project package on 2026-08-12
(re-synced 2026-08-16 for US-23's IN-list shorthand + unsupported-operator
error), for the same reason `_vendored_ingestion/` exists (see that
package's __init__.py): this desktop app ships as its own standalone zip,
independent of Gal's local checkout layout for the other `logscan_*`
projects.

One deliberate, disclosed deviation from "byte-for-byte": `engine.py`'s
`from logscan_storage.store import row_to_dict` is a *cross-package*
import in the original (logscan_query depending on logscan_storage as a
sibling project) -- vendored here, both live under this same
`logscan_desktop_app` package, so that one line is adjusted to
`from logscan_desktop_app._vendored_storage.store import row_to_dict`.
Nothing else is hand-edited; re-vendor from the source packages rather
than patching these copies independently if the language/compiler change
upstream.
"""

from .ast_nodes import And, Field, FieldIn, Not, Or, Text
from .compiler import compile_ast
from .engine import QueryEngine
from .errors import QueryError
from .parser import parse

__all__ = [
    "QueryEngine",
    "QueryError",
    "parse",
    "compile_ast",
    "And",
    "Or",
    "Not",
    "Field",
    "FieldIn",
    "Text",
]
