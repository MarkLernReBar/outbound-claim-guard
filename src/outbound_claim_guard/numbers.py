"""Span-based numeric claim extraction and grounding comparison."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from outbound_claim_guard.patterns import (
    DEFAULT_OPTION_STRUCTURED_KEYS,
    NON_CLAIM_NUMBER_CONTEXTS,
    PRECISE_NUMBER_RE,
    RENDERED_OPTION_INDEX_RE,
)

_SCALE_MULTIPLIERS: dict[str, Decimal] = {
    "k": Decimal("1000"),
    "thousand": Decimal("1000"),
    "m": Decimal("1000000"),
    "million": Decimal("1000000"),
    "b": Decimal("1000000000"),
    "billion": Decimal("1000000000"),
}

_TOKEN_PARTS_RE: re.Pattern[str] = re.compile(
    r"^\s*(?P<currency>[$€£])?\s*(?P<number>[0-9][0-9,]*(?:\.[0-9]+)?)"
    r"\s*(?P<suffix>%|thousand|million|billion|[KMBkmb])?\s*$"
)


@dataclass(frozen=True, slots=True)
class NumericClaimSpan:
    raw: str
    canonical: str
    start: int
    end: int


def _format_decimal(value: Decimal) -> str:
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def canonicalize_number(raw: str) -> str:
    """Normalize a numeric token while preserving currency and percent markers.

    Examples:
        "$1.5M" -> "$1500000"
        "$1,500,000" -> "$1500000"
        "42%" -> "42%"
        "4,500" -> "4500"
    """
    match = _TOKEN_PARTS_RE.fullmatch(raw)
    if match is None:
        return raw.replace(",", "").replace(" ", "")

    currency = match.group("currency") or ""
    number_str = match.group("number").replace(",", "")
    suffix = (match.group("suffix") or "").strip().lower()

    try:
        numeric_value = Decimal(number_str)
    except InvalidOperation:
        return raw.replace(",", "").replace(" ", "")

    if suffix == "%":
        return f"{_format_decimal(numeric_value)}%"

    if suffix in _SCALE_MULTIPLIERS:
        numeric_value *= _SCALE_MULTIPLIERS[suffix]

    return f"{currency}{_format_decimal(numeric_value)}"


def rendered_option_index_spans(
    text: str,
    structured: Any,
    *,
    option_keys: tuple[str, ...] = DEFAULT_OPTION_STRUCTURED_KEYS,
) -> list[tuple[int, int]]:
    """Return digit spans for renderer-emitted ``Option N:`` prefixes bounded by structured rows."""
    if not isinstance(structured, Mapping):
        return []
    option_count = 0
    for key in option_keys:
        rows = structured.get(key)
        if isinstance(rows, (list, tuple)):
            option_count = max(option_count, len(rows))
    if option_count <= 0:
        return []
    return [
        match.span(1)
        for match in RENDERED_OPTION_INDEX_RE.finditer(text)
        if 1 <= int(match.group(1)) <= option_count
    ]


def extract_precise_numbers(text: str) -> set[str]:
    """Extract every canonicalized precise numeral from text without boilerplate exclusions."""
    return {canonicalize_number(match.group(0)) for match in PRECISE_NUMBER_RE.finditer(text)}


def extract_evidence_numbers(values: Iterable[str]) -> set[str]:
    """Extract canonicalized numeric claims grounded across evidence strings."""
    grounded: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if text:
            grounded.update(extract_precise_numbers(text))
    return grounded


def extract_claim_spans(
    text: str,
    structured: Any = None,
    *,
    option_keys: tuple[str, ...] = DEFAULT_OPTION_STRUCTURED_KEYS,
) -> tuple[NumericClaimSpan, ...]:
    """Extract numeric claims with character spans, dropping fail-closed boilerplate spans."""
    excluded_spans = [
        match.span()
        for pattern in NON_CLAIM_NUMBER_CONTEXTS
        for match in pattern.finditer(text)
    ]
    excluded_spans.extend(
        rendered_option_index_spans(text, structured, option_keys=option_keys)
    )

    claims: list[NumericClaimSpan] = []
    for match in PRECISE_NUMBER_RE.finditer(text):
        start, end = match.span()
        if any(span_start <= start and end <= span_end for span_start, span_end in excluded_spans):
            continue
        raw = match.group(0)
        claims.append(
            NumericClaimSpan(
                raw=raw,
                canonical=canonicalize_number(raw),
                start=start,
                end=end,
            )
        )
    return tuple(claims)


def extract_claim_numbers(
    text: str,
    structured: Any = None,
    *,
    option_keys: tuple[str, ...] = DEFAULT_OPTION_STRUCTURED_KEYS,
) -> set[str]:
    """Return canonicalized numeric claims present in outbound copy."""
    return {
        span.canonical
        for span in extract_claim_spans(text, structured, option_keys=option_keys)
    }


def find_ungrounded_claims(
    text: str,
    grounded_values: Iterable[str],
    structured: Any = None,
    *,
    option_keys: tuple[str, ...] = DEFAULT_OPTION_STRUCTURED_KEYS,
) -> tuple[NumericClaimSpan, ...]:
    """Return every claim span in copy whose canonical number is absent from grounded evidence."""
    grounded_numbers = extract_evidence_numbers(grounded_values)
    copy_spans = extract_claim_spans(text, structured, option_keys=option_keys)
    ungrounded_numbers = {span.canonical for span in copy_spans} - grounded_numbers
    if not ungrounded_numbers:
        return ()
    return tuple(span for span in copy_spans if span.canonical in ungrounded_numbers)
