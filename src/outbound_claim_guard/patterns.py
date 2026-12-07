"""Compiled fail-closed regex patterns for outbound safety and numeric exclusions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

FindingSeverity = Literal["review_required", "blocked"]

STABLE_REASON_CODE_RE: re.Pattern[str] = re.compile(r"^[a-z][a-z0-9_-]{0,119}$")


def is_stable_reason_code(value: object) -> bool:
    """Return True when value is a valid stable snake_case reason code."""
    return isinstance(value, str) and bool(STABLE_REASON_CODE_RE.fullmatch(value.strip()))


@dataclass(frozen=True, slots=True)
class PatternRule:
    rule_id: str
    pattern: re.Pattern[str]
    severity: FindingSeverity
    message: str


LEAK_RULES: tuple[PatternRule, ...] = (
    PatternRule(
        rule_id="markdown_research_heading",
        pattern=re.compile(
            r"(?im)(?:^|\n|\s[-–—]\s+)#{1,6}\s*(?:insights?|research|analysis|findings?|notes?)\b"
        ),
        severity="blocked",
        message="Outbound copy contains an internal markdown research heading.",
    ),
    PatternRule(
        rule_id="internal_research_label",
        pattern=re.compile(
            r"(?i)\b(?:insights found|research notes?|agent notes?|contact research|"
            r"company research|internal reasoning|internal analysis|vendor notes?|"
            r"corporate pages)\s*[:\-]"
        ),
        severity="blocked",
        message="Outbound copy contains an internal research or reasoning label.",
    ),
    PatternRule(
        rule_id="contact_discovery_note",
        pattern=re.compile(
            r"(?i)\b(?:the following|this) contact is (?:available|listed|found) publicly\b|"
            r"\b(?:available|listed) publicly and can be used for (?:initial\s+)?outreach\b|"
            r"\bcan be used for (?:initial\s+)?outreach\s*:"
        ),
        severity="blocked",
        message="Outbound copy leaks a contact-discovery provenance note.",
    ),
    PatternRule(
        rule_id="prompt_instruction_leak",
        pattern=re.compile(
            r"(?i)\b(?:your task is|return (?:valid\s+)?json(?: only)?|"
            r"do not include this reasoning|follow (?:these|the) instructions|"
            r"you are (?:an?|the) [^.\n]{0,80}\b(?:agent|copywriter))\b"
        ),
        severity="blocked",
        message="Outbound copy leaks a prompt instruction.",
    ),
    PatternRule(
        rule_id="prompt_markup_leak",
        pattern=re.compile(
            r"(?i)</?(?:task|sequence|sequence_strategy|recipient|research|"
            r"research_confidence|signals|usable_tags|internal_reasoning|"
            r"output_format)(?:\s|>)"
        ),
        severity="blocked",
        message="Outbound copy leaks prompt XML markup.",
    ),
    PatternRule(
        rule_id="serialized_internal_field",
        pattern=re.compile(
            r"(?i)[\"']?(?:proposed_subject|proposed_body|personalization_reasoning|"
            r"internal_reasoning|data_sources)[\"']?\s*:"
        ),
        severity="blocked",
        message="Outbound copy leaks a serialized internal payload field.",
    ),
    PatternRule(
        rule_id="internal_scoring_language",
        pattern=re.compile(
            r"(?i)\b(?:icp score|fit score|research confidence|confidence score|"
            r"candidate score|signal coverage)\s*[:=]"
        ),
        severity="blocked",
        message="Outbound copy leaks internal scoring metadata.",
    ),
    PatternRule(
        rule_id="code_fenced_payload",
        pattern=re.compile(r"(?i)```\s*(?:json|xml|yaml)?"),
        severity="blocked",
        message="Outbound copy contains a code-fenced payload block.",
    ),
    PatternRule(
        rule_id="raw_source_url",
        pattern=re.compile(
            r"(?i)(?:\b(?:source|research|evidence|citation)s?\b\s*"
            r"(?::|[-–—]|\[[0-9]+\])?\s*(?:\([^)]*\)\s*)?https?://\S+|"
            r"\[(?:source|research|evidence|citation)[^\]]{0,60}\]\(https?://[^)]+\))"
        ),
        severity="blocked",
        message="Outbound copy contains a raw internal citation URL.",
    ),
    PatternRule(
        rule_id="unsupported_personalization_placeholder",
        pattern=re.compile(r"(?i)\[(?:missing|unknown|unsupported)\s*:[^\]]+\]"),
        severity="blocked",
        message="Outbound copy contains an unresolved missing-personalization placeholder.",
    ),
    PatternRule(
        rule_id="explicit_unverified_claim",
        pattern=re.compile(r"(?i)\b(?:unsupported|unverified|irrelevant)\s+claim\s*[:\-]"),
        severity="blocked",
        message="Outbound copy contains an explicit unverified-claim marker.",
    ),
)

REVIEW_RULES: tuple[PatternRule, ...] = (
    PatternRule(
        rule_id="generic_company_fallback",
        pattern=re.compile(r"(?i)\b(?:generic company|generic outreach)\b"),
        severity="review_required",
        message="Outbound copy contains generic fallback phrasing.",
    ),
    PatternRule(
        rule_id="weak_personalization",
        pattern=re.compile(
            r"(?i)\b(?:no personalization available|personalization unavailable|"
            r"(?:at|for|within) your (?:company|business)|teams? like yours)\b"
        ),
        severity="review_required",
        message="Outbound copy relies on weak generic personalization phrasing.",
    ),
)

UNRESOLVED_MERGE_TAG_RE: re.Pattern[str] = re.compile(r"\{\{[^{}]+\}\}")
URL_RE: re.Pattern[str] = re.compile(r"https?://[^\s<>)\]}'\"]+", re.IGNORECASE)
COMPETITOR_WORD_RE: re.Pattern[str] = re.compile(r"(?i)\bcompetitor(?:s|['’]s)?\b")

_NUM_CORE = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_SCALE_SUFFIX = r"(?:[KMBkmb]|\s+(?i:thousand|million|billion))"

PRECISE_NUMBER_RE: re.Pattern[str] = re.compile(
    rf"(?<![\w])(?:"
    rf"[$€£]\s*{_NUM_CORE}{_SCALE_SUFFIX}?|"
    rf"{_NUM_CORE}%|"
    rf"{_NUM_CORE}{_SCALE_SUFFIX}|"
    rf"{_NUM_CORE}"
    rf")(?![\w])"
)

# Month names are exact tokens (not prefixes) so "marketing 20 doors" stays a claim.
# "May" is case-sensitive so the modal verb "may" never opens a date span.
_MONTH = (
    r"(?:(?i:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)|May)"
)

# Bounded to valid calendar days 1-31 so "december 40 doors" stays a claim.
_DAY = r"(?:3[01]|[12]\d|0?[1-9])(?i:st|nd|rd|th)?"

# Closed-class trailing function words safe after a date or year. Keep "us"
# lowercase so uppercase "US" in "August 2000 US stores" fails closed as a claim.
_YEAR_TRAILING = (
    r"(?:(?i:and|or|but|we|i|you|your|our|they|their|them|it|its|he|she|"
    r"the|this|that|these|those|to|for|with|at|on|in|as|so|then|when|while|"
    r"after|before|since|already|now|alone|onwards?|ago|itself)|us)"
)

# Fail-closed lookahead: exclude a date/year numeral only when the next token
# cannot be a counted noun (punctuation, end of string, or a closed function word).
_NO_COUNTED_NOUN_AFTER = rf"(?!\s+(?!{_YEAR_TRAILING}\b)\w)"

NON_CLAIM_NUMBER_CONTEXTS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b\d{1,3}\s*[-–—]?\s*"
        r"(?:secs?|seconds?|mins?|minutes?|hrs?|hours?)\b"
    ),
    re.compile(
        r"(?i)(?:\b(?:[01]?\d|2[0-3]):[0-5]\d(?:\s*[ap]\.?m\.?)?(?!\w)|"
        r"(?<![$€£\w])(?:1[0-2]|0?[1-9])\s*[ap]\.?m\.?(?!\w))"
    ),
    re.compile(
        rf"\b{_MONTH}\b\.?\s*{_DAY}\s*,\s*(?:19|20)\d{{2}}(?![\w%+]){_NO_COUNTED_NOUN_AFTER}|"
        rf"\b{_MONTH}\b\.?\s*{_DAY}\b{_NO_COUNTED_NOUN_AFTER}|"
        rf"\b{_DAY}\s*(?i:of\s+)?{_MONTH}\b{_NO_COUNTED_NOUN_AFTER}"
    ),
    re.compile(
        r"(?i)\b[1-9](?:\s*[-–—]\s*[1-9])?\s+"
        r"(?:(?:quick|short|brief|simple|specific|concrete|fast|open)\s+)?"
        r"(?:questions?|things?|ideas?|options?|ways?|reasons?|points?|notes?|"
        r"examples?|slots?|steps?|thoughts?|lines?)\b"
    ),
    re.compile(
        r"(?:(?i:\b(?:in|since|by|from|until|till|during|before|after|"
        r"circa|between|throughout|founded|established|est|copyright|"
        r"as\s+of|back\s+in)\s+)|©\s*|(?i:\(c\)\s*))"
        r"(?:19|20)\d{2}(?![\w%+])"
        rf"{_NO_COUNTED_NOUN_AFTER}"
    ),
    re.compile(
        rf"\b{_MONTH}\b\.?\s*(?:19|20)\d{{2}}(?![\w%+]){_NO_COUNTED_NOUN_AFTER}"
    ),
)

RENDERED_OPTION_INDEX_RE: re.Pattern[str] = re.compile(
    r"(?m)^Option[ \t]+(\d{1,2}):(?=[ \t]|$)"
)

DEFAULT_OPTION_STRUCTURED_KEYS: tuple[str, ...] = (
    "options",
    "message_options",
    "linkedin_options",
    "talk_tracks",
)
