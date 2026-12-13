"""Redaction applied before a note is stored, so the history never holds raw data."""

from __future__ import annotations

import re

# Fictional samples only; the tokens keep the sentence readable for the operator
# while making the original value impossible to recover from any stored version.
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"), "[REDACTED_ID]"),
    (re.compile(r"(?<!\d)\d{16,19}(?!\d)"), "[REDACTED_CARD]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[REDACTED_EMAIL]"),
)


def redact(text: str | None) -> str | None:
    """Replace contact-shaped values; idempotent, so re-storing is safe."""
    if text is None:
        return None
    result = text
    for pattern, token in _PATTERNS:
        result = pattern.sub(token, result)
    return result
