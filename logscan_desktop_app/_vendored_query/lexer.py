"""Tokenizer for the LogScan query language (US-08; US-23 adds FIELD_IN +
unsupported-symbol detection).

Hand-written rather than a single regex, specifically so error messages can
point at *where* in the query string something went wrong (a raw regex
mismatch just says "no match" -- not useful to show a user per AC3).

Token kinds: LPAREN, RPAREN, AND, OR, NOT, FIELD (name, value pair from
`field:value` or `field:"quoted value"`), FIELD_IN (name, values-tuple pair
from `field:(A,B,C)` -- US-23 AC1), PHRASE ("quoted text"), WORD (bare
free-text token).

US-23 AC2: a bare token made up ENTIRELY of operator-like punctuation
(`+`, `|`, `&`, `!`, `~`, `^`, in any combination -- e.g. `+`, `&&`, `||`)
raises a QueryError naming the symbol and pointing at AND/OR/NOT, instead
of silently becoming a WORD that requires that literal punctuation to
appear in the log text (which it essentially never does, so the query
would otherwise return a silent, unexplained 0 matches -- the exact
`error + warn` scenario a real Gal test session hit, see
`claude/us-23-query-operators-notes.md`). A token that MIXES letters/digits
with these symbols (e.g. `C++`, `foo!`) is left alone -- only a token
that's punctuation-only is treated as an operator-shaped mistake.
"""

from .errors import QueryError

__all__ = ["tokenize"]

_KEYWORDS = {"AND", "OR", "NOT"}

# US-23 AC2: characters that look like a boolean/logic operator from another
# query language (Lucene's `+`/`-`, C-style `&&`/`||`/`!`, regex-ish `^`) but
# aren't supported here -- AND/OR/NOT/parentheses/IN-list are the only
# supported forms. A WORD token consisting ENTIRELY of these characters is
# almost certainly a mistyped operator, not a real search term.
_OPERATOR_LIKE_CHARS = set("+|&!~^")


def tokenize(text: str):
    tokens = []
    i, n = 0, len(text)

    while i < n:
        c = text[i]

        if c.isspace():
            i += 1
            continue

        if c == "(":
            tokens.append(("LPAREN", "(", i))
            i += 1
            continue

        if c == ")":
            tokens.append(("RPAREN", ")", i))
            i += 1
            continue

        if c == '"':
            end = text.find('"', i + 1)
            if end == -1:
                raise QueryError(
                    f'Unterminated quoted phrase starting at position {i} — add a closing " .'
                )
            tokens.append(("PHRASE", text[i + 1:end], i))
            i = end + 1
            continue

        # Bare token: read up to the next whitespace/paren, but don't split a quoted
        # value embedded after a colon (e.g. source:"payment service").
        start = i
        j = i
        while j < n and not text[j].isspace() and text[j] not in "()":
            if text[j] == '"':
                end = text.find('"', j + 1)
                if end == -1:
                    raise QueryError(
                        f'Unterminated quoted value starting at position {j} — add a closing " .'
                    )
                j = end + 1
                continue
            j += 1
        word = text[start:j]
        i = j

        upper = word.upper()
        if upper in _KEYWORDS:
            tokens.append((upper, word, start))
            continue

        if ":" in word and not word.startswith(":"):
            field, _, value = word.partition(":")
            if not field:
                raise QueryError(f'Empty field name in {word!r} at position {start} — use e.g. severity:{value}.')

            # US-23 AC1: IN-list shorthand, field:(A,B,C) -- the bare-token
            # scan above stops at "(" (it's excluded from the word-body
            # characters), so `word` is just "field:" here and `text[i]`
            # is the "(" immediately following it whenever this shorthand
            # is used with no space before the paren (e.g.
            # `severity:(ERROR,FATAL)`, not `severity: (ERROR,FATAL)` --
            # the latter is a plain `field:` with no value, still an error,
            # same as before this feature existed).
            if value == "" and i < n and text[i] == "(":
                close = text.find(")", i + 1)
                if close == -1:
                    raise QueryError(
                        f"Missing closing ')' for the IN-list starting at position {i} "
                        f"-- use e.g. {field}:(A,B,C)."
                    )
                inner = text[i + 1:close]
                # Disclosed simplification: split on every comma, unconditionally --
                # a quoted item containing a literal comma (e.g. source:("a,b.log",c.log))
                # would be split incorrectly. Not handled: severity/source/format/logger
                # values in practice don't contain commas, so this hasn't been a real
                # need; a comma-aware quoted-item scanner would be the fix if it ever is.
                items = []
                for raw_item in inner.split(","):
                    item = raw_item.strip()
                    if item.startswith('"') and item.endswith('"') and len(item) >= 2:
                        item = item[1:-1]
                    if item == "":
                        raise QueryError(
                            f"Empty item in IN-list {field}:({inner}) at position {i} "
                            f"-- remove the extra comma, or use e.g. {field}:(A,B,C)."
                        )
                    items.append(item)
                tokens.append(("FIELD_IN", (field, tuple(items)), start))
                i = close + 1
                continue

            if value.startswith('"') and value.endswith('"') and len(value) >= 2:
                value = value[1:-1]
            if value == "":
                raise QueryError(f'Field {field!r} at position {start} has no value — use e.g. {field}:ERROR.')
            tokens.append(("FIELD", (field, value), start))
            continue

        # US-23 AC2: a punctuation-only token that looks like an operator
        # from another query language (+, |, &&, !, ...) but isn't one
        # here -- reject loudly rather than silently treating it as a
        # literal free-text term (see this module's own docstring).
        if word and all(ch in _OPERATOR_LIKE_CHARS for ch in word):
            raise QueryError(
                f"{word!r} at position {start} isn't a supported operator here -- "
                f"use AND, OR, or NOT instead (e.g. severity:ERROR OR severity:WARN)."
            )

        tokens.append(("WORD", word, start))

    return tokens
