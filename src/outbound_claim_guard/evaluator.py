"""Pure outbound content safety evaluator, canonical hashing, and receipt projection."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from outbound_claim_guard.numbers import find_ungrounded_claims
from outbound_claim_guard.patterns import (
    COMPETITOR_WORD_RE,
    DEFAULT_OPTION_STRUCTURED_KEYS,
    LEAK_RULES,
    REVIEW_RULES,
    UNRESOLVED_MERGE_TAG_RE,
    URL_RE,
    FindingSeverity,
    is_stable_reason_code,
)

CANONICALIZATION_VERSION = "outbound-content-v1"
VALIDATOR_VERSION = "outbound-claim-guard-v1"
MAX_GROUNDED_SIGNAL_VALUES = 60

SafetyStatus = Literal["not_checked", "passed", "review_required", "blocked", "stale"]
EvaluationDecision = Literal["passed", "review_required", "blocked"]

SAFETY_STATUSES: tuple[SafetyStatus, ...] = (
    "not_checked",
    "passed",
    "review_required",
    "blocked",
    "stale",
)


@dataclass(frozen=True, slots=True)
class SafetyFinding:
    rule_id: str
    severity: FindingSeverity
    field: str
    message: str
    matched_text: str = ""
    char_start: int | None = None
    char_end: int | None = None
    byte_start: int | None = None
    byte_end: int | None = None
    canonical_value: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "field": self.field,
            "message": self.message,
            "matched_text": self.matched_text,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "canonical_value": self.canonical_value,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SafetyFinding:
        severity = payload["severity"]
        if severity not in ("blocked", "review_required"):
            raise ValueError(f"Unsupported finding severity: {severity!r}")
        return cls(
            rule_id=str(payload["rule_id"]),
            severity=severity,
            field=str(payload["field"]),
            message=str(payload["message"]),
            matched_text=str(payload.get("matched_text", "")),
            char_start=payload.get("char_start"),
            char_end=payload.get("char_end"),
            byte_start=payload.get("byte_start"),
            byte_end=payload.get("byte_end"),
            canonical_value=str(payload.get("canonical_value", "")),
        )


@dataclass(frozen=True, slots=True)
class GroundingEvidence:
    grounded_signal_values: tuple[str, ...] = ()
    source_urls: tuple[str, ...] = ()
    competitor_names: tuple[str, ...] = ()
    has_grounding_context: bool = False
    unsupported_personalization: bool = False
    weak_personalization: bool = False

    @classmethod
    def coerce(cls, raw: GroundingEvidence | Mapping[str, Any] | None) -> GroundingEvidence:
        if raw is None:
            return cls()
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            raise TypeError("evidence must be a GroundingEvidence instance, a mapping, or None")

        raw_values = raw.get("grounded_signal_values") or ()
        deduped_values: list[str] = []
        for item in raw_values:
            text = str(item or "").strip()
            if text and text not in deduped_values:
                deduped_values.append(text)
        bounded_values = tuple(deduped_values[:MAX_GROUNDED_SIGNAL_VALUES])

        source_urls = tuple(
            sorted(
                {
                    str(url).strip().rstrip(".,;:").lower()
                    for url in (raw.get("source_urls") or ())
                    if str(url or "").strip()
                }
            )
        )
        competitor_names = tuple(
            sorted(
                {
                    str(name).strip().lower()
                    for name in (raw.get("competitor_names") or ())
                    if str(name or "").strip()
                }
            )
        )

        if "has_grounding_context" in raw:
            has_context = bool(raw["has_grounding_context"])
        else:
            has_context = bool(bounded_values)

        return cls(
            grounded_signal_values=bounded_values,
            source_urls=source_urls,
            competitor_names=competitor_names,
            has_grounding_context=has_context,
            unsupported_personalization=bool(raw.get("unsupported_personalization", False)),
            weak_personalization=bool(raw.get("weak_personalization", False)),
        )

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "competitor_names": sorted(self.competitor_names),
            "grounded_signal_values": sorted(self.grounded_signal_values),
            "has_grounding_context": self.has_grounding_context,
            "source_urls": sorted(self.source_urls),
            "unsupported_personalization": self.unsupported_personalization,
            "weak_personalization": self.weak_personalization,
        }


@dataclass(frozen=True, slots=True)
class SafetyVerdict:
    decision: EvaluationDecision
    status: SafetyStatus
    canonical_content_sha256: str
    evidence_sha256: str
    validator_version: str
    canonicalization_version: str
    findings: tuple[SafetyFinding, ...]
    reason_codes: tuple[str, ...]
    affected_fields: tuple[str, ...]
    ungrounded_claims: tuple[str, ...]
    repair_action: str

    @property
    def can_send(self) -> bool:
        return self.status == "passed"

    @property
    def needs_pause(self) -> bool:
        return self.status in {"blocked", "review_required", "stale"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "status": self.status,
            "can_send": self.can_send,
            "needs_pause": self.needs_pause,
            "canonical_content_sha256": self.canonical_content_sha256,
            "evidence_sha256": self.evidence_sha256,
            "validator_version": self.validator_version,
            "canonicalization_version": self.canonicalization_version,
            "reason_codes": list(self.reason_codes),
            "affected_fields": list(self.affected_fields),
            "ungrounded_claims": list(self.ungrounded_claims),
            "repair_action": self.repair_action,
            "findings": [finding.to_dict() for finding in self.findings],
        }


@dataclass(frozen=True, slots=True)
class SafetyReceipt:
    receipt_key: str
    message_id: str
    boundary: str
    decision: EvaluationDecision
    canonical_content_sha256: str
    evidence_sha256: str
    validator_version: str
    canonicalization_version: str
    review_acknowledged: bool
    actor_type: str
    actor_id: str
    reason_codes: tuple[str, ...]
    affected_fields: tuple[str, ...]
    findings: tuple[SafetyFinding, ...]
    repair_action: str
    created_at: str
    inherited_ack_receipt_key: str = ""
    metadata: tuple[tuple[str, Any], ...] = ()

    @property
    def can_send(self) -> bool:
        return self.decision == "passed"

    @property
    def needs_pause(self) -> bool:
        return self.decision != "passed"

    def metadata_dict(self) -> dict[str, Any]:
        return dict(self.metadata)

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_key": self.receipt_key,
            "message_id": self.message_id,
            "boundary": self.boundary,
            "decision": self.decision,
            "can_send": self.can_send,
            "needs_pause": self.needs_pause,
            "canonical_content_sha256": self.canonical_content_sha256,
            "evidence_sha256": self.evidence_sha256,
            "validator_version": self.validator_version,
            "canonicalization_version": self.canonicalization_version,
            "review_acknowledged": self.review_acknowledged,
            "actor_type": self.actor_type,
            "actor_id": self.actor_id,
            "reason_codes": list(self.reason_codes),
            "affected_fields": list(self.affected_fields),
            "repair_action": self.repair_action,
            "created_at": self.created_at,
            "inherited_ack_receipt_key": self.inherited_ack_receipt_key,
            "metadata": self.metadata_dict(),
            "findings": [finding.to_dict() for finding in self.findings],
        }


@dataclass(frozen=True, slots=True)
class SafetyProjection:
    status: SafetyStatus
    can_send: bool
    needs_pause: bool
    current_content_matches_receipt: bool
    current_evidence_matches_receipt: bool
    current_validator_matches_receipt: bool
    receipt_key: str = ""
    boundary: str = ""
    reason_codes: tuple[str, ...] = ()
    primary_reason_code: str = ""
    affected_fields: tuple[str, ...] = ()
    repair_action: str = ""
    repair_allowed: bool = False
    checked_at: str | None = None
    review_acknowledged: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "can_send": self.can_send,
            "needs_pause": self.needs_pause,
            "current_content_matches_receipt": self.current_content_matches_receipt,
            "current_evidence_matches_receipt": self.current_evidence_matches_receipt,
            "current_validator_matches_receipt": self.current_validator_matches_receipt,
            "receipt_key": self.receipt_key,
            "boundary": self.boundary,
            "reason_codes": list(self.reason_codes),
            "primary_reason_code": self.primary_reason_code,
            "affected_fields": list(self.affected_fields),
            "repair_action": self.repair_action,
            "repair_allowed": self.repair_allowed,
            "checked_at": self.checked_at,
            "review_acknowledged": self.review_acknowledged,
        }


def _char_to_byte_span(text: str, start: int, end: int) -> tuple[int, int]:
    byte_start = len(text[:start].encode("utf-8"))
    byte_end = byte_start + len(text[start:end].encode("utf-8"))
    return byte_start, byte_end


def _has_meaningful_value(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(_has_meaningful_value(child) for child in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_meaningful_value(child) for child in value)
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return bool(value)


def canonical_outbound_content_bytes(
    *,
    channel: Any,
    subject: Any = "",
    body: Any = "",
    structured: Any = None,
    canonicalization_version: str = CANONICALIZATION_VERSION,
) -> bytes:
    """Serialize outbound message fields into deterministic UTF-8 bytes for SHA-256 hashing."""
    payload = {
        "body": str(body or ""),
        "canonicalization_version": canonicalization_version,
        "channel": str(channel or "").strip().lower(),
        "structured": structured if structured is not None else {},
        "subject": str(subject or ""),
    }
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")


def canonical_evidence_bytes(
    evidence: GroundingEvidence | Mapping[str, Any] | None,
) -> bytes:
    """Serialize normalized grounding evidence into deterministic UTF-8 bytes."""
    normalized = GroundingEvidence.coerce(evidence)
    return json.dumps(
        normalized.to_canonical_dict(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def compute_content_sha256(
    *,
    channel: Any,
    subject: Any = "",
    body: Any = "",
    structured: Any = None,
    canonicalization_version: str = CANONICALIZATION_VERSION,
) -> str:
    """Return the SHA-256 hex digest of canonical outbound content bytes."""
    return hashlib.sha256(
        canonical_outbound_content_bytes(
            channel=channel,
            subject=subject,
            body=body,
            structured=structured,
            canonicalization_version=canonicalization_version,
        )
    ).hexdigest()


def compute_evidence_sha256(
    evidence: GroundingEvidence | Mapping[str, Any] | None,
) -> str:
    """Return the SHA-256 hex digest of canonical grounding evidence bytes."""
    return hashlib.sha256(canonical_evidence_bytes(evidence)).hexdigest()


def compute_receipt_key(
    *,
    canonical_content_sha256: str,
    validator_version: str,
    canonicalization_version: str,
    evidence_sha256: str,
    review_acknowledged: bool,
) -> str:
    """Compute the content-addressed SHA-256 receipt key over its five binding inputs."""
    identity = {
        "canonical_content_sha256": canonical_content_sha256,
        "canonicalization_version": canonicalization_version,
        "evidence_sha256": evidence_sha256,
        "review_acknowledged": bool(review_acknowledged),
        "validator_version": validator_version,
    }
    raw = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()


def evaluate_outbound_content(
    *,
    channel: Any = "email",
    subject: Any = "",
    body: Any = "",
    structured: Any = None,
    allow_merge_tags: bool = False,
    evidence: GroundingEvidence | Mapping[str, Any] | None = None,
    strict_numeric_grounding: bool = False,
    option_keys: tuple[str, ...] = DEFAULT_OPTION_STRUCTURED_KEYS,
    validator_version: str = VALIDATOR_VERSION,
    canonicalization_version: str = CANONICALIZATION_VERSION,
) -> SafetyVerdict:
    """Evaluate outbound copy deterministically for prompt leaks, missing fields, and claims."""
    channel_key = str(channel or "").strip().lower()
    subject_text = str(subject or "")
    body_text = str(body or "")
    structured_value = structured if structured is not None else {}
    parsed_evidence = GroundingEvidence.coerce(evidence)

    structured_text = json.dumps(
        structured_value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    field_texts = (
        ("subject", subject_text),
        ("body", body_text),
        ("structured", structured_text),
    )

    findings: list[SafetyFinding] = []

    for field_name, text in field_texts:
        for rule in LEAK_RULES:
            for match in rule.pattern.finditer(text):
                start, end = match.span()
                byte_start, byte_end = _char_to_byte_span(text, start, end)
                findings.append(
                    SafetyFinding(
                        rule_id=rule.rule_id,
                        severity=rule.severity,
                        field=field_name,
                        message=rule.message,
                        matched_text=match.group(0),
                        char_start=start,
                        char_end=end,
                        byte_start=byte_start,
                        byte_end=byte_end,
                    )
                )

        if not allow_merge_tags:
            for match in UNRESOLVED_MERGE_TAG_RE.finditer(text):
                start, end = match.span()
                byte_start, byte_end = _char_to_byte_span(text, start, end)
                findings.append(
                    SafetyFinding(
                        rule_id="unresolved_merge_tag",
                        severity="blocked",
                        field=field_name,
                        message="Outbound copy contains an unresolved merge tag.",
                        matched_text=match.group(0),
                        char_start=start,
                        char_end=end,
                        byte_start=byte_start,
                        byte_end=byte_end,
                    )
                )

        for rule in REVIEW_RULES:
            for match in rule.pattern.finditer(text):
                start, end = match.span()
                byte_start, byte_end = _char_to_byte_span(text, start, end)
                findings.append(
                    SafetyFinding(
                        rule_id=rule.rule_id,
                        severity=rule.severity,
                        field=field_name,
                        message=rule.message,
                        matched_text=match.group(0),
                        char_start=start,
                        char_end=end,
                        byte_start=byte_start,
                        byte_end=byte_end,
                    )
                )

        competitor_matches = list(COMPETITOR_WORD_RE.finditer(text))
        if len(competitor_matches) >= 3:
            first = competitor_matches[0]
            start, end = first.span()
            byte_start, byte_end = _char_to_byte_span(text, start, end)
            findings.append(
                SafetyFinding(
                    rule_id="excessive_competitor_language",
                    severity="blocked",
                    field=field_name,
                    message="Outbound copy repeats competitor phrasing three or more times.",
                    matched_text=first.group(0),
                    char_start=start,
                    char_end=end,
                    byte_start=byte_start,
                    byte_end=byte_end,
                )
            )

    if isinstance(structured_value, Mapping):
        for key, rule_id, message in (
            (
                "unsupported_claims",
                "explicit_unverified_claim",
                "Structured payload carries unsupported_claims.",
            ),
            (
                "irrelevant_claims",
                "explicit_unverified_claim",
                "Structured payload carries irrelevant_claims.",
            ),
            (
                "unsupported_personalization",
                "unsupported_personalization_placeholder",
                "Structured payload flags unsupported_personalization.",
            ),
            (
                "unsupported_personalization_fields",
                "unsupported_personalization_placeholder",
                "Structured payload flags unsupported_personalization_fields.",
            ),
        ):
            if structured_value.get(key):
                findings.append(
                    SafetyFinding(
                        rule_id=rule_id,
                        severity="blocked",
                        field="structured",
                        message=message,
                    )
                )

    competitor_candidates: set[str] = set(parsed_evidence.competitor_names)
    if isinstance(structured_value, Mapping):
        for key in ("competitor_names", "competitors"):
            raw_names = structured_value.get(key)
            if isinstance(raw_names, Sequence) and not isinstance(raw_names, (str, bytes)):
                for name in raw_names:
                    cleaned = str(name or "").strip().lower()
                    if cleaned:
                        competitor_candidates.add(cleaned)

    if competitor_candidates:
        prospect_copy = f"{subject_text}\n{body_text}".lower()
        named = sorted(name for name in competitor_candidates if name in prospect_copy)
        if len(named) >= 3:
            for field_name, text in (("subject", subject_text), ("body", body_text)):
                lower_text = text.lower()
                if any(name in lower_text for name in named):
                    findings.append(
                        SafetyFinding(
                            rule_id="excessive_competitor_language",
                            severity="blocked",
                            field=field_name,
                            message="Outbound copy names three or more distinct competitors.",
                            matched_text=", ".join(named),
                        )
                    )

    if parsed_evidence.unsupported_personalization:
        findings.append(
            SafetyFinding(
                rule_id="unsupported_personalization",
                severity="review_required",
                field="evidence",
                message="Upstream evidence flags unsupported personalization.",
            )
        )
    if parsed_evidence.weak_personalization:
        findings.append(
            SafetyFinding(
                rule_id="weak_personalization",
                severity="review_required",
                field="evidence",
                message="Upstream evidence flags weak personalization.",
            )
        )

    if parsed_evidence.source_urls:
        source_url_set = set(parsed_evidence.source_urls)
        for field_name, text in (("subject", subject_text), ("body", body_text)):
            for match in URL_RE.finditer(text):
                normalized_url = match.group(0).rstrip(".,;:").lower()
                if normalized_url in source_url_set:
                    start, end = match.span()
                    byte_start, byte_end = _char_to_byte_span(text, start, end)
                    findings.append(
                        SafetyFinding(
                            rule_id="raw_source_url",
                            severity="blocked",
                            field=field_name,
                            message="Outbound copy echoes an internal evidence source URL.",
                            matched_text=match.group(0),
                            char_start=start,
                            char_end=end,
                            byte_start=byte_start,
                            byte_end=byte_end,
                        )
                    )

    ungrounded_values: set[str] = set()
    if parsed_evidence.has_grounding_context:
        numeric_severity: FindingSeverity = (
            "blocked" if strict_numeric_grounding else "review_required"
        )
        for field_name, text, field_structured in (
            ("subject", subject_text, None),
            ("body", body_text, structured_value),
        ):
            spans = find_ungrounded_claims(
                text,
                parsed_evidence.grounded_signal_values,
                field_structured,
                option_keys=option_keys,
            )
            for span in spans:
                byte_start, byte_end = _char_to_byte_span(text, span.start, span.end)
                ungrounded_values.add(span.canonical)
                findings.append(
                    SafetyFinding(
                        rule_id="ungrounded_numeric_claim",
                        severity=numeric_severity,
                        field=field_name,
                        message=f"Numeric claim {span.raw!r} is absent from grounding evidence.",
                        matched_text=span.raw,
                        char_start=span.start,
                        char_end=span.end,
                        byte_start=byte_start,
                        byte_end=byte_end,
                        canonical_value=span.canonical,
                    )
                )

    has_body_or_structured = bool(body_text.strip()) or _has_meaningful_value(structured_value)
    if not has_body_or_structured:
        findings.append(
            SafetyFinding(
                rule_id="missing_required_content",
                severity="blocked",
                field="body",
                message="Outbound message body and structured payload are both empty.",
            )
        )
    if channel_key in {"email", "video"} and not subject_text.strip():
        findings.append(
            SafetyFinding(
                rule_id="missing_required_content",
                severity="blocked",
                field="subject",
                message=f"Channel {channel_key!r} requires a non-empty subject.",
            )
        )

    reason_codes = tuple(sorted({finding.rule_id for finding in findings}))
    for code in reason_codes:
        if not is_stable_reason_code(code):
            raise ValueError(f"Unstable outbound safety reason code: {code!r}")

    affected_fields = tuple(sorted({finding.field for finding in findings}))
    has_blocked = any(finding.severity == "blocked" for finding in findings)
    has_review = any(finding.severity == "review_required" for finding in findings)

    decision: EvaluationDecision
    repair_action: str
    if has_blocked:
        decision = "blocked"
        repair_action = "edit_content"
    elif has_review:
        decision = "review_required"
        repair_action = "review_personalization"
    else:
        decision = "passed"
        repair_action = ""

    content_sha256 = compute_content_sha256(
        channel=channel_key,
        subject=subject_text,
        body=body_text,
        structured=structured_value,
        canonicalization_version=canonicalization_version,
    )
    evidence_sha256 = compute_evidence_sha256(parsed_evidence)

    return SafetyVerdict(
        decision=decision,
        status=decision,
        canonical_content_sha256=content_sha256,
        evidence_sha256=evidence_sha256,
        validator_version=validator_version,
        canonicalization_version=canonicalization_version,
        findings=tuple(findings),
        reason_codes=reason_codes,
        affected_fields=affected_fields,
        ungrounded_claims=tuple(sorted(ungrounded_values)),
        repair_action=repair_action,
    )


def project_safety_status(
    *,
    receipts: Sequence[SafetyReceipt],
    channel: Any = "email",
    subject: Any = "",
    body: Any = "",
    structured: Any = None,
    evidence: GroundingEvidence | Mapping[str, Any] | None = None,
    validator_version: str = VALIDATOR_VERSION,
    canonicalization_version: str = CANONICALIZATION_VERSION,
    validator_outage: bool = False,
) -> SafetyProjection:
    """Project the closed 5-state safety status via hash checks without running regexes."""
    if validator_outage:
        return SafetyProjection(
            status="blocked",
            can_send=False,
            needs_pause=True,
            current_content_matches_receipt=False,
            current_evidence_matches_receipt=False,
            current_validator_matches_receipt=False,
            boundary="validator_availability",
            reason_codes=("validator_error",),
            primary_reason_code="validator_error",
            repair_action="retry_validation",
            repair_allowed=True,
        )

    if not receipts:
        return SafetyProjection(
            status="not_checked",
            can_send=False,
            needs_pause=False,
            current_content_matches_receipt=False,
            current_evidence_matches_receipt=False,
            current_validator_matches_receipt=False,
            repair_action="run_validation",
            repair_allowed=True,
        )

    current_content_sha256 = compute_content_sha256(
        channel=channel,
        subject=subject,
        body=body,
        structured=structured,
        canonicalization_version=canonicalization_version,
    )
    current_evidence_sha256 = compute_evidence_sha256(evidence)

    matching = [
        receipt
        for receipt in receipts
        if receipt.canonical_content_sha256 == current_content_sha256
        and receipt.evidence_sha256 == current_evidence_sha256
        and receipt.validator_version == validator_version
        and receipt.canonicalization_version == canonicalization_version
    ]
    if not matching:
        latest_any = receipts[-1]
        return SafetyProjection(
            status="stale",
            can_send=False,
            needs_pause=True,
            current_content_matches_receipt=(
                latest_any.canonical_content_sha256 == current_content_sha256
            ),
            current_evidence_matches_receipt=(
                latest_any.evidence_sha256 == current_evidence_sha256
            ),
            current_validator_matches_receipt=(
                latest_any.validator_version == validator_version
                and latest_any.canonicalization_version == canonicalization_version
            ),
            receipt_key=latest_any.receipt_key,
            boundary=latest_any.boundary,
            repair_action="retry_validation",
            repair_allowed=True,
            checked_at=latest_any.created_at,
        )

    latest = matching[-1]
    return SafetyProjection(
        status=latest.decision,
        can_send=(latest.decision == "passed"),
        needs_pause=(latest.decision != "passed"),
        current_content_matches_receipt=True,
        current_evidence_matches_receipt=True,
        current_validator_matches_receipt=True,
        receipt_key=latest.receipt_key,
        boundary=latest.boundary,
        reason_codes=latest.reason_codes,
        primary_reason_code=latest.reason_codes[0] if latest.reason_codes else "",
        affected_fields=latest.affected_fields,
        repair_action=latest.repair_action,
        repair_allowed=(latest.decision != "passed"),
        checked_at=latest.created_at,
        review_acknowledged=latest.review_acknowledged,
    )
