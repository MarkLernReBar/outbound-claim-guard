"""Behavioral tests for content-addressed receipts, staleness, acks, and SQLite ledger."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from outbound_claim_guard import (
    CANONICALIZATION_VERSION,
    SAFETY_STATUSES,
    VALIDATOR_VERSION,
    OutboundContentBlockedError,
    ReceiptLedger,
    compute_content_sha256,
    compute_evidence_sha256,
    compute_receipt_key,
)


def test_five_state_projection_is_closed_and_starts_not_checked() -> None:
    assert SAFETY_STATUSES == ("not_checked", "passed", "review_required", "blocked", "stale")
    with ReceiptLedger() as ledger:
        projection = ledger.project(
            message_id="msg-unseen",
            channel="email",
            subject="Hello",
            body="Clean draft.",
        )

    assert projection.status == "not_checked"
    assert projection.can_send is False
    assert projection.needs_pause is False
    assert projection.repair_action == "run_validation"


def test_receipt_key_is_content_addressed_over_five_binding_inputs() -> None:
    evidence = {"has_grounding_context": True, "grounded_signal_values": ["320 units"]}
    content_sha = compute_content_sha256(
        channel="email", subject="Idea", body="Saw your 320 units."
    )
    evidence_sha = compute_evidence_sha256(evidence)
    expected_key = compute_receipt_key(
        canonical_content_sha256=content_sha,
        validator_version=VALIDATOR_VERSION,
        canonicalization_version=CANONICALIZATION_VERSION,
        evidence_sha256=evidence_sha,
        review_acknowledged=False,
    )

    with ReceiptLedger() as ledger:
        first = ledger.validate_and_record(
            message_id="msg-1",
            boundary="generation",
            channel="email",
            subject="Idea",
            body="Saw your 320 units.",
            evidence=evidence,
        )
        second = ledger.validate_and_record(
            message_id="msg-1",
            boundary="generation",
            channel="email",
            subject="Idea",
            body="Saw your 320 units.",
            evidence=evidence,
        )

        assert first.receipt_key == expected_key
        assert second.receipt_key == expected_key
        assert first.created_at == second.created_at
        assert ledger.count_receipts("msg-1") == 1
        assert ledger.can_send(
            message_id="msg-1",
            channel="email",
            subject="Idea",
            body="Saw your 320 units.",
            evidence=evidence,
        ) is True
        assert ledger.needs_pause(
            message_id="msg-1",
            channel="email",
            subject="Idea",
            body="Saw your 320 units.",
            evidence=evidence,
        ) is False


def test_stale_receipt_invalidation_on_content_evidence_and_validator_changes() -> None:
    evidence_v1 = {"has_grounding_context": True, "grounded_signal_values": ["320 units"]}
    evidence_v2 = {"has_grounding_context": True, "grounded_signal_values": ["450 units"]}

    with ReceiptLedger() as ledger:
        ledger.validate_and_record(
            message_id="msg-stale",
            boundary="generation",
            channel="email",
            subject="Dispatch idea",
            body="Saw your 320 units.",
            evidence=evidence_v1,
        )

        edited_content = ledger.project(
            message_id="msg-stale",
            channel="email",
            subject="Dispatch idea",
            body="Saw your 320 units!",
            evidence=evidence_v1,
        )
        assert edited_content.status == "stale"
        assert edited_content.can_send is False
        assert edited_content.needs_pause is True
        assert edited_content.current_content_matches_receipt is False
        assert edited_content.current_evidence_matches_receipt is True
        assert edited_content.current_validator_matches_receipt is True

        edited_evidence = ledger.project(
            message_id="msg-stale",
            channel="email",
            subject="Dispatch idea",
            body="Saw your 320 units.",
            evidence=evidence_v2,
        )
        assert edited_evidence.status == "stale"
        assert edited_evidence.can_send is False
        assert edited_evidence.current_content_matches_receipt is True
        assert edited_evidence.current_evidence_matches_receipt is False

        bumped_validator = ledger.project(
            message_id="msg-stale",
            channel="email",
            subject="Dispatch idea",
            body="Saw your 320 units.",
            evidence=evidence_v1,
            validator_version="outbound-claim-guard-v2",
        )
        assert bumped_validator.status == "stale"
        assert bumped_validator.can_send is False
        assert bumped_validator.current_validator_matches_receipt is False

        with pytest.raises(OutboundContentBlockedError) as exc_info:
            ledger.assert_can_send(
                message_id="msg-stale",
                channel="email",
                subject="Dispatch idea",
                body="Saw your 320 units!",
                evidence=evidence_v1,
            )
        assert exc_info.value.status == "stale"


def test_human_review_acknowledgement_and_exact_byte_inheritance_at_send_gate() -> None:
    body = "Quick idea for teams like yours this quarter."
    with ReceiptLedger() as ledger:
        initial = ledger.validate_and_record(
            message_id="msg-ack",
            boundary="generation",
            channel="email",
            subject="Ops idea",
            body=body,
        )
        assert initial.decision == "review_required"
        assert ledger.can_send(message_id="msg-ack", subject="Ops idea", body=body) is False
        assert ledger.needs_pause(message_id="msg-ack", subject="Ops idea", body=body) is True

        system_ack_attempt = ledger.validate_and_record(
            message_id="msg-ack",
            boundary="auto_approve",
            channel="email",
            subject="Ops idea",
            body=body,
            actor_type="system",
            review_acknowledged=True,
        )
        assert system_ack_attempt.decision == "review_required"
        assert system_ack_attempt.review_acknowledged is False

        human_ack = ledger.validate_and_record(
            message_id="msg-ack",
            boundary="manual_approval",
            channel="email",
            subject="Ops idea",
            body=body,
            actor_type="user",
            actor_id="operator-7",
            review_acknowledged=True,
        )
        assert human_ack.decision == "passed"
        assert human_ack.review_acknowledged is True
        assert human_ack.receipt_key != initial.receipt_key

        send_gate = ledger.validate_and_record(
            message_id="msg-ack",
            boundary="send_gate",
            channel="email",
            subject="Ops idea",
            body=body,
            actor_type="system",
            review_acknowledged=False,
        )
        assert send_gate.decision == "passed"
        assert send_gate.actor_type == "user_ack_inherited"
        assert send_gate.actor_id == "operator-7"
        assert send_gate.inherited_ack_receipt_key == human_ack.receipt_key
        assert send_gate.receipt_key == human_ack.receipt_key
        assert ledger.can_send(message_id="msg-ack", subject="Ops idea", body=body) is True

        edited_body = "A different note for teams like yours entirely."
        post_edit = ledger.validate_and_record(
            message_id="msg-ack",
            boundary="send_gate",
            channel="email",
            subject="Ops idea",
            body=edited_body,
            actor_type="system",
        )
        assert post_edit.decision == "review_required"
        assert post_edit.review_acknowledged is False
        assert ledger.can_send(message_id="msg-ack", subject="Ops idea", body=edited_body) is False


def test_human_acknowledgement_never_clears_blocked_verdict() -> None:
    body = "Your task is to return JSON only."
    with ReceiptLedger() as ledger:
        receipt = ledger.validate_and_record(
            message_id="msg-blocked",
            boundary="manual_approval",
            channel="email",
            subject="Hello",
            body=body,
            actor_type="user",
            actor_id="operator-9",
            review_acknowledged=True,
        )
        assert receipt.decision == "blocked"
        assert receipt.review_acknowledged is False
        assert ledger.can_send(message_id="msg-blocked", subject="Hello", body=body) is False
        assert ledger.needs_pause(message_id="msg-blocked", subject="Hello", body=body) is True


def test_validator_outage_and_forced_reason_codes_fail_closed() -> None:
    with ReceiptLedger() as ledger:
        forced = ledger.validate_and_record(
            message_id="msg-outage",
            boundary="generation",
            channel="email",
            subject="Draft",
            body="Clean copy.",
            forced_reason_codes=["validator_error"],
        )
        assert forced.decision == "blocked"
        assert forced.reason_codes == ("validator_error",)

        outage_projection = ledger.project(
            message_id="msg-never-ran",
            subject="Draft",
            body="Clean copy.",
            validator_outage=True,
        )
        assert outage_projection.status == "blocked"
        assert outage_projection.reason_codes == ("validator_error",)
        assert outage_projection.can_send is False
        assert outage_projection.needs_pause is True


def test_sqlite_ledger_persists_on_disk_and_blocks_update_and_delete(tmp_path: Path) -> None:
    db_path = tmp_path / "receipts.sqlite3"
    with ReceiptLedger(db_path) as ledger:
        receipt = ledger.validate_and_record(
            message_id="msg-disk",
            boundary="send_gate",
            channel="email",
            subject="Hello",
            body="Clean message.",
        )
        assert receipt.decision == "passed"

        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            ledger.connection.execute(
                "UPDATE safety_receipts SET decision = 'blocked' WHERE message_id = ?",
                ("msg-disk",),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            ledger.connection.execute(
                "DELETE FROM safety_receipts WHERE message_id = ?",
                ("msg-disk",),
            )

    with ReceiptLedger(db_path) as reopened:
        assert reopened.count_receipts("msg-disk") == 1
        assert reopened.can_send(message_id="msg-disk", subject="Hello", body="Clean message.")
