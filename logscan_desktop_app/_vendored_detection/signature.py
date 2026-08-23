"""Computes a clustering signature for a Normalized Log Record (US-09 AC1).

A signature is (error_type, normalized_message, normalized_stack) -- two
records with the same signature are the same "issue"; anything different
in any of the three parts is a different issue. Exposed as both a short
hash (a stable, compact dict key / display id) and the full readable
fingerprint text (useful for debugging/tests -- "why did these two group
together?" is answerable by eye, not just by comparing opaque hashes).
"""

import hashlib
from dataclasses import dataclass
from typing import Optional

from .normalize import extract_error_type, normalize_stack_trace, normalize_text

__all__ = ["Signature", "compute_signature"]


@dataclass(frozen=True)
class Signature:
    key: str  # short stable hash, used as the cluster dict key
    error_type: Optional[str]
    fingerprint: str  # the full readable "error_type|normalized_message|normalized_stack" text


def compute_signature(record, max_stack_frames: int = 6) -> Signature:
    message = record.message or ""
    stack_trace = record.stack_trace
    error_type = extract_error_type(message, stack_trace)
    normalized_message = normalize_text(message)
    normalized_stack = normalize_stack_trace(stack_trace, max_stack_frames) if stack_trace else ""

    # Fall back to the record's parser format when no exception type could be
    # extracted at all, so structurally-different unrecognized/plain lines don't
    # all collapse into one bucket just because none of them named an exception.
    type_component = error_type or f"format:{record.format}"
    fingerprint = f"{type_component}|{normalized_message}|{normalized_stack}"
    key = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:16]

    return Signature(key=key, error_type=error_type, fingerprint=fingerprint)
