"""Cell-level text classification shared by detection and operators.

The important distinction is not "does this cell contain a digit" but
"what kind of numeric-looking cell is it".  A clean number is left alone, a
number with a separate unit can be extracted, and a locale-dependent form
must be sent to a human instead of guessed.
"""

from __future__ import annotations

import math
import re
from typing import Any

import pandas as pd

NUMBER_TOKEN = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")
_DATE_LIKE = re.compile(
    r"^\s*(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\s*$"
)
_ASCII_LETTER = re.compile(r"[A-Za-z_]")

# Conservative, dataset-independent missing markers.  These are never used as
# imputation references and may never be rewritten by map_categories.  The
# list is deliberately short: a dataset card may extend it later, but the
# harness must not need one to stay safe on the common cases.
SENTINEL_TOKENS = frozenset({
    "?",
    "??",
    "-",
    "--",
    "n/a",
    "null",
    "none",
    "nan",
    "missing",
    "unknown",
})


def _as_text(value: Any) -> str | None:
    if value is None or value is pd.NA:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return str(value)


def classify_numeric_text(value: Any) -> str:
    """Return one of: missing, clean, extractable, ambiguous, date_like,
    identifier, not_numeric.

    `extractable` means there is exactly one numeric token and the remaining
    text is separated from it (whitespace, currency sign, percent, or CJK).
    `ambiguous` means the cell could be read as more than one number or as a
    locale-dependent decimal/thousands form.
    """

    text = _as_text(value)
    if text is None:
        return "missing"
    text = text.strip()
    if text == "":
        return "missing"

    try:
        float(text)
    except ValueError:
        pass
    else:
        return "clean"

    if _DATE_LIKE.match(text):
        return "date_like"

    spans = list(NUMBER_TOKEN.finditer(text))
    if not spans:
        return "not_numeric"
    if len(spans) > 1:
        return "ambiguous"

    span = spans[0]
    before = text[: span.start()]
    after = text[span.end():]

    # A digit glued to an ASCII letter is an identifier, not a number with a
    # unit: A1, v2.0, item3.  CJK units are fine because they are not ASCII.
    if before and _ASCII_LETTER.match(before[-1]):
        return "identifier"
    if after and _ASCII_LETTER.match(after[0]):
        return "identifier"

    if before or after:
        # A single numeric token surrounded by separators is the only form we
        # let an operator touch.  Everything else (commas, slashes, other
        # digits) was already caught by the span count or is punctuation that
        # changes the meaning.
        left_ok = (not before) or before[-1].isspace() or before[-1] in "$€£¥%"
        right_ok = (
            (not after)
            or after[0].isspace()
            or after[0] in "%"
            or not after[0].isascii()
        )
        if left_ok and right_ok:
            return "extractable"
        return "ambiguous"
    return "clean"


def is_sentinel(value: Any) -> bool:
    text = _as_text(value)
    if text is None:
        return False
    return text.strip().casefold() in SENTINEL_TOKENS


def sentinel_key(value: Any) -> str | None:
    """Canonical key for a sentinel value, preserving the stripped spelling."""
    text = _as_text(value)
    if text is None:
        return None
    stripped = text.strip()
    if stripped.casefold() in SENTINEL_TOKENS:
        return stripped
    return None