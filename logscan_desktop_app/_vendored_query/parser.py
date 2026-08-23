"""Recursive-descent parser for the LogScan query language (US-08; US-23
adds FIELD_IN).

Grammar (highest to lowest precedence: NOT binds tighter than implicit-AND,
which binds tighter than explicit AND, which binds tighter than OR):

    query      := or_expr
    or_expr    := and_expr (OR and_expr)*
    and_expr   := not_expr ((AND)? not_expr)*      -- adjacent terms are an implicit AND,
                                                       same as most search engines: `error database`
                                                       means `error AND database`
    not_expr   := NOT? primary
    primary    := '(' or_expr ')' | FIELD | FIELD_IN | WORD | PHRASE

AC1 requires "field filters, free-text search, AND/OR/NOT, and time range" --
field filters and free text are both primaries (Field / Text nodes), time
range is just two more field names (since/until, or after/before) handled
uniformly with the rest in compiler.py, and AND/OR/NOT are the three
combinators above. US-23 AC1 adds FIELD_IN (`field:(A,B,C)`) as a fourth
primary -- syntactically it's a single leaf token from the lexer (not
sugar expanded to an Or-chain at this layer), so it's just one more case
in `_primary()`, same validation (allowed-field check) as plain FIELD.
"""

from .ast_nodes import And, Field, FieldIn, Not, Or, Text
from .errors import QueryError
from .lexer import tokenize

__all__ = ["parse"]

ALLOWED_FIELDS = {"severity", "source", "format", "logger", "since", "after", "until", "before"}


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def _peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _advance(self):
        tok = self._peek()
        self.pos += 1
        return tok

    def parse(self):
        if not self.tokens:
            raise QueryError("Empty query — enter a search term, e.g. severity:ERROR or a keyword.")
        node = self._or_expr()
        trailing = self._peek()
        if trailing is not None:
            kind, val, pos = trailing
            raise QueryError(
                f"Unexpected {val!r} at position {pos} — check for a missing AND/OR or an unmatched ')'."
            )
        return node

    def _or_expr(self):
        left = self._and_expr()
        while self._peek() and self._peek()[0] == "OR":
            self._advance()
            right = self._and_expr()
            left = Or(left, right)
        return left

    def _and_expr(self):
        left = self._not_expr()
        while True:
            tok = self._peek()
            if tok is None or tok[0] in ("RPAREN", "OR"):
                break
            if tok[0] == "AND":
                self._advance()
                left = And(left, self._not_expr())
            else:
                # implicit AND between two adjacent terms
                left = And(left, self._not_expr())
        return left

    def _not_expr(self):
        tok = self._peek()
        if tok and tok[0] == "NOT":
            self._advance()
            return Not(self._not_expr())
        return self._primary()

    def _primary(self):
        tok = self._peek()
        if tok is None:
            raise QueryError("Expected a search term but the query ended — check for a trailing AND/OR/NOT.")
        kind, val, pos = tok

        if kind == "LPAREN":
            self._advance()
            node = self._or_expr()
            closing = self._peek()
            if closing is None or closing[0] != "RPAREN":
                raise QueryError(f"Missing closing ')' for the '(' at position {pos}.")
            self._advance()
            return node

        if kind == "RPAREN":
            raise QueryError(f"Unexpected ')' at position {pos} with no matching '('.")

        if kind in ("AND", "OR"):
            raise QueryError(
                f"{val!r} at position {pos} needs a search term on both sides "
                f"(e.g. severity:ERROR {val} source:app.log)."
            )

        if kind == "FIELD":
            self._advance()
            field, value = val
            field_lower = field.lower()
            if field_lower not in ALLOWED_FIELDS:
                raise QueryError(
                    f"Unknown field {field!r} at position {pos}. "
                    f"Supported fields: {', '.join(sorted(ALLOWED_FIELDS))}."
                )
            return Field(field_lower, value)

        if kind == "FIELD_IN":
            self._advance()
            field, values = val
            field_lower = field.lower()
            if field_lower not in ALLOWED_FIELDS:
                raise QueryError(
                    f"Unknown field {field!r} at position {pos}. "
                    f"Supported fields: {', '.join(sorted(ALLOWED_FIELDS))}."
                )
            return FieldIn(field_lower, values)

        if kind == "WORD":
            self._advance()
            return Text(val, is_phrase=False)

        if kind == "PHRASE":
            self._advance()
            return Text(val, is_phrase=True)

        raise QueryError(f"Unexpected token {val!r} at position {pos}.")


def parse(query_text: str):
    """Parses a LogScan query string into an AST (And/Or/Not/Field/FieldIn/Text).
    Raises QueryError with a human-readable message on anything invalid --
    never returns a partial/best-guess tree."""
    tokens = tokenize(query_text)
    return _Parser(tokens).parse()
