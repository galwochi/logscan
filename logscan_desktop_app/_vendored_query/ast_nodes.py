"""AST node types for the LogScan query language (US-08; US-23 adds FieldIn).

A parsed query is a tree of these six node types -- three boolean
combinators (And/Or/Not) over three kinds of leaves (Field/FieldIn/Text).
compiler.py walks this tree to produce SQL; nothing here knows about SQL
or storage.
"""

from dataclasses import dataclass

__all__ = ["And", "Or", "Not", "Field", "FieldIn", "Text"]


@dataclass(frozen=True)
class And:
    left: object
    right: object


@dataclass(frozen=True)
class Or:
    left: object
    right: object


@dataclass(frozen=True)
class Not:
    expr: object


@dataclass(frozen=True)
class Field:
    """A `field:value` term, e.g. severity:ERROR."""
    name: str
    value: str


@dataclass(frozen=True)
class FieldIn:
    """US-23 AC1: an IN-list shorthand term, e.g. severity:(ERROR,FATAL) --
    equivalent to severity:ERROR OR severity:FATAL, but expressed (and
    compiled) as a single SQL IN(...) clause instead of a chain of ORs."""
    name: str
    values: tuple


@dataclass(frozen=True)
class Text:
    """A free-text search term -- a bare word or a "quoted phrase"."""
    value: str
    is_phrase: bool = False
