"""Behavioral tests for prompt-leak blocking, review triggers, and canonical hashing."""

from __future__ import annotations

import pytest

from outbound_claim_guard import (
    canonical_outbound_content_bytes,
    evaluate_outbound_content,
    is_stable_reason_code,
)


def test_canonical_hash_binds_exact_unicode_and_line_endings() -> None:
    first = evaluate_outbound_content(
        channel="email",
        subject="Hello",
        body="Hi José\r\nLine 2",
        structured={"z": "Ω", "a": 1},
    )
    same_order_invariant = evaluate_outbound_content(
        channel="  EMAIL  ",
        subject="Hello",
        body="Hi José\r\nLine 2",
        structured={"a": 1, "z": "Ω"},
    )
    different_newline = evaluate_outbound_content(
        channel="email",
        subject="Hello",
        body="Hi José\nLine 2",
        structured={"a": 1, "z": "Ω"},
    )

    assert first.decision == "passed"
    assert first.can_send is True
    assert first.needs_pause is False
    assert first.reason_codes == ()
    assert first.canonical_content_sha256 == same_order_invariant.canonical_content_sha256
    assert first.canonical_content_sha256 != different_newline.canonical_content_sha256
    assert b"\xc3\xa9" in canonical_outbound_content_bytes(
        channel="email", subject="Hello", body="Hi José"
    )


@pytest.mark.parametrize(
    ("subject", "body", "expected_rule"),
    [
        ("Update", "## Insights\nTeam expanded.", "markdown_research_heading"),
        ("Update", "Quick intro - ### Research\nFound open roles.", "markdown_research_heading"),
        ("Insights Found: Northwind", "Checking in today.", "internal_research_label"),
        ("Update", "Research notes: verify billing stack.", "internal_research_label"),
        (
            "Update",
            "This contact is listed publicly and can be used for initial outreach.",
            "contact_discovery_note",
        ),
        ("Update", "Your task is to write a concise email.", "prompt_instruction_leak"),
        ("Update", "Return valid JSON only.", "prompt_instruction_leak"),
        ("Update", "You are an expert B2B copywriter.", "prompt_instruction_leak"),
        ("Update", "<internal_reasoning>pick angle B</internal_reasoning>", "prompt_markup_leak"),
        ("Update", "<output_format>plain text</output_format>", "prompt_markup_leak"),
        ("Update", '{"proposed_body": "Hi Alex"}', "serialized_internal_field"),
        ("Update", "personalization_reasoning: strong fit", "serialized_internal_field"),
        ("Update", "ICP score: 0.92 across regions.", "internal_scoring_language"),
        ("Update", "signal coverage = 0.85", "internal_scoring_language"),
        ("Update", "```json\n{\"ok\": true}\n```", "code_fenced_payload"),
        ("Update", "Source: https://research.example/dossier", "raw_source_url"),
        ("Update", "See [evidence link](https://research.example/p1)", "raw_source_url"),
        (
            "Update",
            "Saw [missing: company metric] on your page.",
            "unsupported_personalization_placeholder",
        ),
        ("Update", "Unsupported claim: fastest vendor in sector.", "explicit_unverified_claim"),
        ("Hi {{first_name}}", "Quick question on dispatch.", "unresolved_merge_tag"),
    ],
)
def test_every_leak_pattern_blocks_with_exact_char_and_byte_spans(
    subject: str,
    body: str,
    expected_rule: str,
) -> None:
    verdict = evaluate_outbound_content(channel="email", subject=subject, body=body)

    assert verdict.decision == "blocked"
    assert verdict.can_send is False
    assert verdict.needs_pause is True
    assert verdict.repair_action == "edit_content"
    assert expected_rule in verdict.reason_codes

    matching = [f for f in verdict.findings if f.rule_id == expected_rule]
    assert matching
    finding = matching[0]
    assert finding.severity == "blocked"
    assert finding.char_start is not None
    assert finding.char_end is not None
    assert finding.byte_start is not None
    assert finding.byte_end is not None

    source = subject if finding.field == "subject" else body
    assert source[finding.char_start : finding.char_end] == finding.matched_text
    raw_bytes = source.encode("utf-8")
    assert raw_bytes[finding.byte_start : finding.byte_end].decode("utf-8") == finding.matched_text


def test_multibyte_utf8_byte_spans_track_exact_offsets() -> None:
    body = "Café résumé — {{first_name}} ready"
    verdict = evaluate_outbound_content(channel="email", subject="Hi", body=body)

    assert verdict.decision == "blocked"
    finding = verdict.findings[0]
    assert finding.rule_id == "unresolved_merge_tag"
    assert finding.matched_text == "{{first_name}}"
    assert finding.char_start is not None and finding.char_end is not None
    assert finding.byte_start is not None and finding.byte_end is not None
    assert finding.byte_start > finding.char_start
    assert body.encode("utf-8")[finding.byte_start : finding.byte_end] == b"{{first_name}}"


def test_allow_merge_tags_permits_template_placeholders_only_when_opted_in() -> None:
    blocked = evaluate_outbound_content(
        channel="email",
        subject="Hi {{first_name}}",
        body="Open to comparing notes?",
        allow_merge_tags=False,
    )
    allowed = evaluate_outbound_content(
        channel="email",
        subject="Hi {{first_name}}",
        body="Open to comparing notes?",
        allow_merge_tags=True,
    )

    assert blocked.decision == "blocked"
    assert blocked.reason_codes == ("unresolved_merge_tag",)
    assert allowed.decision == "passed"
    assert allowed.reason_codes == ()


def test_structured_payload_leaks_and_provenance_flags_block() -> None:
    verdict = evaluate_outbound_content(
        channel="email",
        subject="A comparison",
        body=(
            "Acme Ops, Contoso Flow, and Fabrikam Suite each handle routing differently.\n"
            "Source: https://research.example/internal"
        ),
        structured={
            "competitor_names": ["Acme Ops", "Contoso Flow", "Fabrikam Suite"],
            "unsupported_claims": ["Unverified category-leader statement"],
            "unsupported_personalization_fields": ["revenue_band"],
        },
    )

    assert verdict.decision == "blocked"
    assert "excessive_competitor_language" in verdict.reason_codes
    assert "explicit_unverified_claim" in verdict.reason_codes
    assert "unsupported_personalization_placeholder" in verdict.reason_codes
    assert "raw_source_url" in verdict.reason_codes


def test_repeating_competitor_word_three_times_blocks() -> None:
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Quick comparison",
        body=(
            "One competitor charges extra, another competitor locks data, "
            "and a third competitor stalls."
        ),
    )

    assert verdict.decision == "blocked"
    assert verdict.reason_codes == ("excessive_competitor_language",)


def test_echoed_evidence_source_url_blocks_even_without_citation_prefix() -> None:
    source_urls = [f"https://research.example/source-{idx}" for idx in range(25)]
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Quick note",
        body=f"Saw this update at {source_urls[-1]}.",
        evidence={"source_urls": source_urls},
    )

    assert verdict.decision == "blocked"
    assert "raw_source_url" in verdict.reason_codes
    url_finding = [f for f in verdict.findings if f.rule_id == "raw_source_url"][0]
    assert url_finding.matched_text == f"{source_urls[-1]}."


@pytest.mark.parametrize(
    ("body", "expected_rule"),
    [
        ("Generic outreach for this account.", "generic_company_fallback"),
        ("Built for a generic company workflow.", "generic_company_fallback"),
        ("Quick idea for teams like yours this quarter.", "weak_personalization"),
        ("A practical rollout plan for your business.", "weak_personalization"),
        ("No personalization available for this draft.", "weak_personalization"),
    ],
)
def test_review_triggers_require_review_not_hard_block(
    body: str,
    expected_rule: str,
) -> None:
    verdict = evaluate_outbound_content(channel="email", subject="A quick idea", body=body)

    assert verdict.decision == "review_required"
    assert verdict.can_send is False
    assert verdict.needs_pause is True
    assert verdict.repair_action == "review_personalization"
    assert expected_rule in verdict.reason_codes


def test_evidence_flags_emit_review_required() -> None:
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Operational note",
        body="Happy to share the benchmark breakdown.",
        evidence={
            "unsupported_personalization": True,
            "weak_personalization": True,
        },
    )

    assert verdict.decision == "review_required"
    assert verdict.reason_codes == ("unsupported_personalization", "weak_personalization")
    assert verdict.affected_fields == ("evidence",)


def test_missing_required_subject_or_body_blocks() -> None:
    no_subject = evaluate_outbound_content(channel="email", subject="   ", body="Hello Dana.")
    no_body = evaluate_outbound_content(channel="email", subject="Hello", body="   ")
    sms_no_subject = evaluate_outbound_content(channel="sms", subject="", body="Hi Dana.")

    assert no_subject.decision == "blocked"
    assert no_subject.reason_codes == ("missing_required_content",)
    assert no_subject.affected_fields == ("subject",)

    assert no_body.decision == "blocked"
    assert no_body.reason_codes == ("missing_required_content",)
    assert no_body.affected_fields == ("body",)

    assert sms_no_subject.decision == "passed"


def test_stable_reason_code_validation() -> None:
    assert is_stable_reason_code("ungrounded_numeric_claim") is True
    assert is_stable_reason_code("rule-v2") is True
    assert is_stable_reason_code("Bad Space") is False
    assert is_stable_reason_code("123_starts_with_digit") is False
    assert is_stable_reason_code("") is False
