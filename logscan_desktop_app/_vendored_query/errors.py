"""US-08 AC3: "Invalid queries return a clear error, not a silent empty result."

QueryError carries a human-readable message written to be shown directly to
a user, not a stack trace -- every raise site in lexer.py/parser.py/
compiler.py explains *what* was wrong and, where possible, *how to fix it*
(e.g. naming the supported fields when an unknown one is used).
"""

__all__ = ["QueryError"]


class QueryError(Exception):
    pass
