"""Offline demonstration of outbound-claim-guard (zero network, zero LLM calls)."""

from __future__ import annotations

from outbound_claim_guard import ReceiptLedger, evaluate_outbound_content


def main() -> None:
    evidence = {
        "has_grounding_context": True,
        "grounded_signal_values": [
            "Annual revenue reached $1,500,000",
            "Fleet size is 320 units across two hubs",
            "Dispatch SLA improved 42% after rollout",
        ],
        "source_urls": ["https://research.example/northwind-dossier"],
    }

    print("== 1. Passing grounded outbound email ==")
    grounded_subject = "Dispatch notes for your 320 units"
    grounded_body = (
        "Hi Dana,\n"
        "Saw Northwind crossed $1.5M and lifted SLA compliance 42% across 320 units. "
        "Open to a 15 min call at 3:30 PM on Aug 19?"
    )
    passed = evaluate_outbound_content(
        channel="email",
        subject=grounded_subject,
        body=grounded_body,
        evidence=evidence,
    )
    print(
        f"   decision={passed.decision} can_send={passed.can_send} "
        f"ungrounded={list(passed.ungrounded_claims)} "
        f"content_sha256={passed.canonical_content_sha256[:16]}..."
    )
    assert passed.decision == "passed"

    print("\n== 2. Blocking a hallucinated metric email ==")
    hallucinated_body = (
        "Hi Dana,\n"
        "In August, 2000 units turned over while your team was marketing 20 doors "
        "at a 64% margin."
    )
    review_verdict = evaluate_outbound_content(
        channel="email",
        subject="August turnover metrics",
        body=hallucinated_body,
        evidence=evidence,
    )
    strict_verdict = evaluate_outbound_content(
        channel="email",
        subject="August turnover metrics",
        body=hallucinated_body,
        evidence=evidence,
        strict_numeric_grounding=True,
    )
    print(
        f"   default_policy -> decision={review_verdict.decision} "
        f"can_send={review_verdict.can_send} "
        f"ungrounded={list(review_verdict.ungrounded_claims)}"
    )
    print(
        f"   strict_policy  -> decision={strict_verdict.decision} "
        f"can_send={strict_verdict.can_send} "
        f"spans={[(f.matched_text, f.char_start, f.char_end) for f in strict_verdict.findings]}"
    )
    assert review_verdict.decision == "review_required"
    assert strict_verdict.decision == "blocked"

    print("\n== 3. Catching leaked prompt heading, XML markup, and unresolved tag ==")
    leaked = evaluate_outbound_content(
        channel="email",
        subject="Hi {{first_name}}",
        body=(
            "## Insights\n"
            "<internal_reasoning>Use the cost angle</internal_reasoning>\n"
            '"proposed_body": "See https://research.example/northwind-dossier"'
        ),
        evidence=evidence,
    )
    print(
        f"   decision={leaked.decision} can_send={leaked.can_send} "
        f"reason_codes={list(leaked.reason_codes)}"
    )
    assert leaked.decision == "blocked"

    print("\n== 4. Append-only SQLite receipt ledger and stale-receipt invalidation ==")
    with ReceiptLedger(":memory:") as ledger:
        receipt = ledger.validate_and_record(
            message_id="draft-104",
            boundary="generation",
            channel="email",
            subject=grounded_subject,
            body=grounded_body,
            evidence=evidence,
        )
        before_edit = ledger.project(
            message_id="draft-104",
            channel="email",
            subject=grounded_subject,
            body=grounded_body,
            evidence=evidence,
        )
        edited_body = grounded_body.replace("320 units", "450 units")
        after_edit = ledger.project(
            message_id="draft-104",
            channel="email",
            subject=grounded_subject,
            body=edited_body,
            evidence=evidence,
        )
        print(
            f"   recorded receipt_key={receipt.receipt_key[:16]}... "
            f"status={before_edit.status} can_send={before_edit.can_send}"
        )
        print(
            f"   after 1-number edit -> status={after_edit.status} "
            f"can_send={after_edit.can_send} needs_pause={after_edit.needs_pause} "
            f"content_matches={after_edit.current_content_matches_receipt}"
        )
        assert before_edit.status == "passed"
        assert after_edit.status == "stale"
        assert after_edit.can_send is False
        assert after_edit.needs_pause is True

    print("\nALL DEMOS PASSED (zero network, zero LLM calls).")


if __name__ == "__main__":
    main()
