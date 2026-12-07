"""Append-only SQLite and in-memory safety receipt store with policy gates."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from outbound_claim_guard.evaluator import (
    CANONICALIZATION_VERSION,
    VALIDATOR_VERSION,
    EvaluationDecision,
    GroundingEvidence,
    SafetyFinding,
    SafetyProjection,
    SafetyReceipt,
    compute_content_sha256,
    compute_evidence_sha256,
    compute_receipt_key,
    evaluate_outbound_content,
    project_safety_status,
)
from outbound_claim_guard.patterns import (
    DEFAULT_OPTION_STRUCTURED_KEYS,
    is_stable_reason_code,
)

_ACK_ACTOR_TYPES = frozenset({"user", "user_ack_inherited"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS safety_receipts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_key TEXT NOT NULL,
    message_id TEXT NOT NULL,
    boundary TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('passed', 'review_required', 'blocked')),
    canonical_content_sha256 TEXT NOT NULL,
    evidence_sha256 TEXT NOT NULL,
    validator_version TEXT NOT NULL,
    canonicalization_version TEXT NOT NULL,
    review_acknowledged INTEGER NOT NULL CHECK (review_acknowledged IN (0, 1)),
    actor_type TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    reason_codes_json TEXT NOT NULL,
    affected_fields_json TEXT NOT NULL,
    findings_json TEXT NOT NULL,
    repair_action TEXT NOT NULL,
    inherited_ack_receipt_key TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (message_id, boundary, receipt_key, decision)
);

CREATE INDEX IF NOT EXISTS idx_safety_receipts_message_seq
    ON safety_receipts (message_id, seq);

CREATE INDEX IF NOT EXISTS idx_safety_receipts_hashes
    ON safety_receipts (canonical_content_sha256, evidence_sha256, validator_version);

CREATE TRIGGER IF NOT EXISTS trg_safety_receipts_no_update
BEFORE UPDATE ON safety_receipts
BEGIN
    SELECT RAISE(ABORT, 'safety_receipts rows are append-only and cannot be updated');
END;

CREATE TRIGGER IF NOT EXISTS trg_safety_receipts_no_delete
BEFORE DELETE ON safety_receipts
BEGIN
    SELECT RAISE(ABORT, 'safety_receipts rows are append-only and cannot be deleted');
END;
"""


class OutboundContentBlockedError(ValueError):
    """Raised when an outbound message fails the send policy gate."""

    def __init__(self, projection: SafetyProjection) -> None:
        self.projection = projection
        self.status = projection.status
        self.reason_codes = projection.reason_codes
        primary = projection.primary_reason_code or projection.status
        super().__init__(f"Outbound send blocked ({projection.status}): {primary}")


class ReceiptLedger:
    """Append-only SQLite safety receipt store supporting in-memory and on-disk durability."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._path = str(path)
        self._conn = sqlite3.connect(self._path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def __enter__(self) -> ReceiptLedger:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        self._conn.close()

    def _row_to_receipt(self, row: sqlite3.Row) -> SafetyReceipt:
        findings = tuple(
            SafetyFinding.from_dict(item) for item in json.loads(row["findings_json"])
        )
        metadata_obj = json.loads(row["metadata_json"])
        metadata_pairs = tuple(sorted(metadata_obj.items()))
        decision: EvaluationDecision = row["decision"]
        return SafetyReceipt(
            receipt_key=row["receipt_key"],
            message_id=row["message_id"],
            boundary=row["boundary"],
            decision=decision,
            canonical_content_sha256=row["canonical_content_sha256"],
            evidence_sha256=row["evidence_sha256"],
            validator_version=row["validator_version"],
            canonicalization_version=row["canonicalization_version"],
            review_acknowledged=bool(row["review_acknowledged"]),
            actor_type=row["actor_type"],
            actor_id=row["actor_id"],
            reason_codes=tuple(json.loads(row["reason_codes_json"])),
            affected_fields=tuple(json.loads(row["affected_fields_json"])),
            findings=findings,
            repair_action=row["repair_action"],
            created_at=row["created_at"],
            inherited_ack_receipt_key=row["inherited_ack_receipt_key"],
            metadata=metadata_pairs,
        )

    def list_receipts(self, message_id: str) -> tuple[SafetyReceipt, ...]:
        """Return all receipts recorded for message_id in append order."""
        rows = self._conn.execute(
            "SELECT * FROM safety_receipts WHERE message_id = ? ORDER BY seq ASC",
            (message_id,),
        ).fetchall()
        return tuple(self._row_to_receipt(row) for row in rows)

    def count_receipts(self, message_id: str | None = None) -> int:
        if message_id is None:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM safety_receipts").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM safety_receipts WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        return int(row["n"]) if row is not None else 0

    def find_inherited_acknowledgement(
        self,
        *,
        message_id: str,
        canonical_content_sha256: str,
        evidence_sha256: str,
        validator_version: str,
        canonicalization_version: str,
        reason_codes: Sequence[str],
    ) -> SafetyReceipt | None:
        """Return the newest prior exact-byte human acknowledgement covering all reason codes."""
        rows = self._conn.execute(
            """
            SELECT * FROM safety_receipts
            WHERE message_id = ?
              AND decision = 'passed'
              AND review_acknowledged = 1
              AND canonical_content_sha256 = ?
              AND evidence_sha256 = ?
              AND validator_version = ?
              AND canonicalization_version = ?
            ORDER BY seq DESC
            """,
            (
                message_id,
                canonical_content_sha256,
                evidence_sha256,
                validator_version,
                canonicalization_version,
            ),
        ).fetchall()
        required = set(reason_codes)
        for row in rows:
            receipt = self._row_to_receipt(row)
            if required.issubset(set(receipt.reason_codes)):
                return receipt
        return None

    def validate_and_record(
        self,
        *,
        message_id: str,
        boundary: str = "default",
        channel: Any = "email",
        subject: Any = "",
        body: Any = "",
        structured: Any = None,
        evidence: GroundingEvidence | Mapping[str, Any] | None = None,
        allow_merge_tags: bool = False,
        strict_numeric_grounding: bool = False,
        option_keys: tuple[str, ...] = DEFAULT_OPTION_STRUCTURED_KEYS,
        review_acknowledged: bool = False,
        actor_type: str = "system",
        actor_id: str = "",
        inherit_acknowledgement: bool = True,
        forced_reason_codes: Sequence[str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        validator_version: str = VALIDATOR_VERSION,
        canonicalization_version: str = CANONICALIZATION_VERSION,
    ) -> SafetyReceipt:
        """Evaluate content, apply exact-byte ack rules, and append an immutable receipt."""
        clean_message_id = str(message_id or "").strip()
        if not clean_message_id:
            raise ValueError("message_id must be a non-empty string")
        clean_boundary = str(boundary or "default").strip() or "default"
        clean_actor_type = str(actor_type or "system").strip() or "system"
        clean_actor_id = str(actor_id or "").strip()
        parsed_evidence = GroundingEvidence.coerce(evidence)

        inherited_ack_key = ""
        effective_ack = False

        if forced_reason_codes:
            forced_codes = tuple(sorted({str(code).strip() for code in forced_reason_codes}))
            for code in forced_codes:
                if not is_stable_reason_code(code):
                    raise ValueError(f"Unstable outbound safety reason code: {code!r}")
            content_sha256 = compute_content_sha256(
                channel=channel,
                subject=subject,
                body=body,
                structured=structured,
                canonicalization_version=canonicalization_version,
            )
            evidence_sha256 = compute_evidence_sha256(parsed_evidence)
            decision: EvaluationDecision = "blocked"
            reason_codes = forced_codes
            affected_fields: tuple[str, ...] = ()
            findings: tuple[SafetyFinding, ...] = ()
            repair_action = "retry_validation"
        else:
            verdict = evaluate_outbound_content(
                channel=channel,
                subject=subject,
                body=body,
                structured=structured,
                allow_merge_tags=allow_merge_tags,
                evidence=parsed_evidence,
                strict_numeric_grounding=strict_numeric_grounding,
                option_keys=option_keys,
                validator_version=validator_version,
                canonicalization_version=canonicalization_version,
            )
            content_sha256 = verdict.canonical_content_sha256
            evidence_sha256 = verdict.evidence_sha256
            decision = verdict.decision
            reason_codes = verdict.reason_codes
            affected_fields = verdict.affected_fields
            findings = verdict.findings
            repair_action = verdict.repair_action

            if decision == "review_required":
                if review_acknowledged and clean_actor_type in _ACK_ACTOR_TYPES:
                    decision = "passed"
                    repair_action = ""
                    effective_ack = True
                elif inherit_acknowledgement:
                    inherited = self.find_inherited_acknowledgement(
                        message_id=clean_message_id,
                        canonical_content_sha256=content_sha256,
                        evidence_sha256=evidence_sha256,
                        validator_version=validator_version,
                        canonicalization_version=canonicalization_version,
                        reason_codes=reason_codes,
                    )
                    if inherited is not None:
                        decision = "passed"
                        repair_action = ""
                        effective_ack = True
                        clean_actor_type = "user_ack_inherited"
                        clean_actor_id = inherited.actor_id
                        inherited_ack_key = inherited.receipt_key

        receipt_key = compute_receipt_key(
            canonical_content_sha256=content_sha256,
            validator_version=validator_version,
            canonicalization_version=canonicalization_version,
            evidence_sha256=evidence_sha256,
            review_acknowledged=effective_ack,
        )
        created_at = datetime.now(UTC).isoformat()
        metadata_payload = dict(metadata or {})

        self._conn.execute(
            """
            INSERT OR IGNORE INTO safety_receipts (
                receipt_key,
                message_id,
                boundary,
                decision,
                canonical_content_sha256,
                evidence_sha256,
                validator_version,
                canonicalization_version,
                review_acknowledged,
                actor_type,
                actor_id,
                reason_codes_json,
                affected_fields_json,
                findings_json,
                repair_action,
                inherited_ack_receipt_key,
                metadata_json,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_key,
                clean_message_id,
                clean_boundary,
                decision,
                content_sha256,
                evidence_sha256,
                validator_version,
                canonicalization_version,
                1 if effective_ack else 0,
                clean_actor_type,
                clean_actor_id,
                json.dumps(list(reason_codes)),
                json.dumps(list(affected_fields)),
                json.dumps([finding.to_dict() for finding in findings]),
                repair_action,
                inherited_ack_key,
                json.dumps(metadata_payload, sort_keys=True, default=str),
                created_at,
            ),
        )
        self._conn.commit()

        stored = self._conn.execute(
            """
            SELECT * FROM safety_receipts
            WHERE message_id = ? AND boundary = ? AND receipt_key = ? AND decision = ?
            """,
            (clean_message_id, clean_boundary, receipt_key, decision),
        ).fetchone()
        if stored is None:
            raise RuntimeError("Failed to read back persisted safety receipt")
        return self._row_to_receipt(stored)

    def project(
        self,
        *,
        message_id: str,
        channel: Any = "email",
        subject: Any = "",
        body: Any = "",
        structured: Any = None,
        evidence: GroundingEvidence | Mapping[str, Any] | None = None,
        validator_version: str = VALIDATOR_VERSION,
        canonicalization_version: str = CANONICALIZATION_VERSION,
        validator_outage: bool = False,
    ) -> SafetyProjection:
        """Project the current 5-state safety status for message_id without re-running regexes."""
        receipts = self.list_receipts(message_id)
        return project_safety_status(
            receipts=receipts,
            channel=channel,
            subject=subject,
            body=body,
            structured=structured,
            evidence=evidence,
            validator_version=validator_version,
            canonicalization_version=canonicalization_version,
            validator_outage=validator_outage,
        )

    def can_send(
        self,
        *,
        message_id: str,
        channel: Any = "email",
        subject: Any = "",
        body: Any = "",
        structured: Any = None,
        evidence: GroundingEvidence | Mapping[str, Any] | None = None,
        validator_version: str = VALIDATOR_VERSION,
        canonicalization_version: str = CANONICALIZATION_VERSION,
        validator_outage: bool = False,
    ) -> bool:
        """Return True only when a current passed receipt binds content, evidence, and version."""
        return self.project(
            message_id=message_id,
            channel=channel,
            subject=subject,
            body=body,
            structured=structured,
            evidence=evidence,
            validator_version=validator_version,
            canonicalization_version=canonicalization_version,
            validator_outage=validator_outage,
        ).can_send

    def needs_pause(
        self,
        *,
        message_id: str,
        channel: Any = "email",
        subject: Any = "",
        body: Any = "",
        structured: Any = None,
        evidence: GroundingEvidence | Mapping[str, Any] | None = None,
        validator_version: str = VALIDATOR_VERSION,
        canonicalization_version: str = CANONICALIZATION_VERSION,
        validator_outage: bool = False,
    ) -> bool:
        """Return True when the current projected status is blocked, review_required, or stale."""
        return self.project(
            message_id=message_id,
            channel=channel,
            subject=subject,
            body=body,
            structured=structured,
            evidence=evidence,
            validator_version=validator_version,
            canonicalization_version=canonicalization_version,
            validator_outage=validator_outage,
        ).needs_pause

    def assert_can_send(
        self,
        *,
        message_id: str,
        channel: Any = "email",
        subject: Any = "",
        body: Any = "",
        structured: Any = None,
        evidence: GroundingEvidence | Mapping[str, Any] | None = None,
        validator_version: str = VALIDATOR_VERSION,
        canonicalization_version: str = CANONICALIZATION_VERSION,
        validator_outage: bool = False,
    ) -> SafetyProjection:
        """Return the projected passed state or raise OutboundContentBlockedError."""
        projection = self.project(
            message_id=message_id,
            channel=channel,
            subject=subject,
            body=body,
            structured=structured,
            evidence=evidence,
            validator_version=validator_version,
            canonicalization_version=canonicalization_version,
            validator_outage=validator_outage,
        )
        if not projection.can_send:
            raise OutboundContentBlockedError(projection)
        return projection
