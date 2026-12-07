"""Behavioral tests for fail-closed span-based numeric claim extraction and grounding."""

from __future__ import annotations

import pytest

from outbound_claim_guard import (
    canonicalize_number,
    evaluate_outbound_content,
    extract_claim_numbers,
    find_ungrounded_claims,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("4,500", "4500"),
        ("1,250,000.50", "1250000.5"),
        ("$1.5M", "$1500000"),
        ("$1.5m", "$1500000"),
        ("$1.5 million", "$1500000"),
        ("$1,500,000", "$1500000"),
        ("$500K", "$500000"),
        ("$2.4B", "$2400000000"),
        ("€400K", "€400000"),
        ("£99", "£99"),
        ("42%", "42%"),
        ("9.50%", "9.5%"),
        ("250K", "250000"),
        ("3.2B", "3200000000"),
    ],
)
def test_canonicalize_number_normalizes_scale_and_preserves_units(
    raw: str,
    expected: str,
) -> None:
    assert canonicalize_number(raw) == expected


def test_grounded_currency_scale_and_percent_claims_pass() -> None:
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Scaling past $1.5M ARR",
        body=(
            "Saw your team reached $1.5M with 42% YoY growth across 780 units. "
            "Open to a 15 min call at 3:30 PM on Aug 19?"
        ),
        evidence={
            "has_grounding_context": True,
            "grounded_signal_values": [
                "Annual revenue crossed $1,500,000",
                "Reported 42.0% year-over-year expansion",
                "Operates 780 units across two regions",
            ],
        },
    )

    assert verdict.decision == "passed"
    assert verdict.can_send is True
    assert verdict.ungrounded_claims == ()
    assert verdict.reason_codes == ()


def test_unit_marker_sensitivity_prevents_dollar_grounding_percent_or_count() -> None:
    percent_vs_dollar = evaluate_outbound_content(
        channel="email",
        subject="Measured idea",
        body="A 72% reduction may be realistic.",
        evidence={
            "has_grounding_context": True,
            "grounded_signal_values": ["$72 budget"],
        },
    )
    scale_mismatch = evaluate_outbound_content(
        channel="email",
        subject="Funding note",
        body="Congratulations on the $1.5 billion milestone.",
        evidence={
            "has_grounding_context": True,
            "grounded_signal_values": ["$1.5 thousand pilot grant"],
        },
    )

    assert percent_vs_dollar.decision == "review_required"
    assert percent_vs_dollar.ungrounded_claims == ("72%",)
    assert scale_mismatch.decision == "review_required"
    assert scale_mismatch.ungrounded_claims == ("$1500000000",)


def test_strict_numeric_grounding_escalates_ungrounded_claims_to_blocked() -> None:
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Portfolio note",
        body="Your 4,500-unit fleet could cut downtime by 38%.",
        evidence={
            "has_grounding_context": True,
            "grounded_signal_values": ["320 units"],
        },
        strict_numeric_grounding=True,
    )

    assert verdict.decision == "blocked"
    assert verdict.can_send is False
    assert verdict.reason_codes == ("ungrounded_numeric_claim",)
    assert verdict.ungrounded_claims == ("38%", "4500")
    assert all(f.severity == "blocked" for f in verdict.findings)


@pytest.mark.parametrize(
    "body",
    [
        "Open to a 15 min call next week?",
        "Open to a 15-min intro call to compare dispatch?",
        "Three formats: 30 minute call, a 2 hours workshop, or 45 mins async.",
        "Does 3:30 PM, 9:30am on Aug 19, or 14:00, suit you?",
        "Can we connect at 2 PM on May 15?",
        "I have 2 quick questions and 1-2 options to compare.",
        "We have been building this since 2019 and shipped it in 2026.",
        "By 2027 the compliance rules change.",
        "We launched in August 2019 and have not looked back.",
        "In August 2019 I started tracking this playbook.",
        "On March 15, 2026, the audit window opens.",
        "In 2026, US warehouses adopted the standard.",
        "© 2026 the whole pipeline is rewritten.",
    ],
)
def test_ordinary_boilerplate_durations_times_dates_and_years_pass(body: str) -> None:
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Practical idea",
        body=body,
        evidence={
            "has_grounding_context": True,
            "grounded_signal_values": ["780 units"],
        },
    )

    assert verdict.decision == "passed"
    assert verdict.ungrounded_claims == ()
    assert verdict.reason_codes == ()


@pytest.mark.parametrize(
    ("body", "expected_claim"),
    [
        ("We saw you marketing 20 doors across the metro.", "20"),
        ("You may 15 accounts this quarter.", "15"),
        ("You may save 15 doors before Q4.", "15"),
        ("We saw May 15 doors open last sprint.", "15"),
        ("By december 40 doors were still unassigned.", "40"),
        ("Deadline is december 40.", "40"),
        ("You manage 2000 units.", "2000"),
        ("You manage 2000 rental units.", "2000"),
        ("You manage 2019 apartment homes.", "2019"),
        ("You manage 1980 multifamily doors.", "1980"),
        ("You manage 2000+ units.", "2000"),
        ("You process 2000 work orders a month.", "2000"),
        ("Your 2024 vendor scorecards need attention.", "2024"),
        ("In August, 2000 units turned over.", "2000"),
        ("Since March, 2000 doors have churned.", "2000"),
        ("By December, 2019 residents had renewed.", "2019"),
        ("In Aug, 2000 work orders piled up.", "2000"),
        ("Last May, 2000 units sat vacant.", "2000"),
        ("In August 2000 units turned over.", "2000"),
        ("In August 2000 US stores opened.", "2000"),
        ("In 2000 US stores opened.", "2000"),
        ("You lost 2019 Aug-start leases.", "2019"),
        ("By March 15 doors had churned.", "15"),
        ("We saw 19 August renewals.", "19"),
        ("On March 15, 2026 units arrived.", "2026"),
    ],
)
def test_fail_closed_exclusions_never_launder_counted_nouns_or_invalid_dates(
    body: str,
    expected_claim: str,
) -> None:
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Portfolio note",
        body=body,
        evidence={
            "has_grounding_context": True,
            "grounded_signal_values": ["780 units"],
        },
    )

    assert verdict.decision == "review_required"
    assert "ungrounded_numeric_claim" in verdict.reason_codes
    assert expected_claim in verdict.ungrounded_claims


def test_boilerplate_exclusion_is_span_scoped_not_value_scoped() -> None:
    evidence = {"has_grounding_context": True, "grounded_signal_values": ["780 units"]}

    safe = evaluate_outbound_content(
        channel="email",
        subject="Dispatch idea",
        body="Open to a 15-min intro call?",
        evidence=evidence,
    )
    reused = evaluate_outbound_content(
        channel="email",
        subject="Dispatch idea",
        body="Open to a 15-min intro call about your 15 sites?",
        evidence=evidence,
    )

    assert safe.decision == "passed"
    assert reused.decision == "review_required"
    assert reused.ungrounded_claims == ("15",)


def _render_options(options: list[dict[str, str]]) -> str:
    lines = ["Message options"]
    for idx, option in enumerate(options, 1):
        lines.append(f"\nOption {idx}: {option['label']}")
        lines.append(option["message"])
    return "\n".join(lines).strip()


def test_rendered_option_indices_pass_when_bounded_by_structured_options() -> None:
    options = [
        {
            "label": "Scale hook",
            "message": "Hi Dana, saw Northwind manages 260 doors. Worth a 15-min call?",
        },
        {
            "label": "Turn-time angle",
            "message": "Hi Dana, turn time usually spikes at 260 doors.",
        },
        {
            "label": "Renewal focus",
            "message": "Hi Dana, happy to share what worked for a peer fleet.",
        },
    ]

    verdict = evaluate_outbound_content(
        channel="linkedin_message",
        subject="Message options",
        body=_render_options(options),
        structured={"options": options},
        evidence={
            "has_grounding_context": True,
            "grounded_signal_values": ["260 doors"],
        },
    )

    assert verdict.decision == "passed"
    assert verdict.ungrounded_claims == ()


def test_option_index_exclusion_fails_closed_for_label_numbers_and_out_of_bounds_indices() -> None:
    evidence = {"has_grounding_context": True, "grounded_signal_values": ["260 doors"]}

    numeral_in_label = evaluate_outbound_content(
        channel="linkedin_message",
        subject="Message options",
        body=_render_options(
            [{"label": "Cuts 34% of turn time", "message": "Hi Dana, worth a look?"}]
        ),
        structured={
            "linkedin_options": [
                {"label": "Cuts 34% of turn time", "message": "Hi Dana, worth a look?"}
            ]
        },
        evidence=evidence,
    )
    assert numeral_in_label.decision == "review_required"
    assert numeral_in_label.ungrounded_claims == ("34%",)

    index_past_two_rows = evaluate_outbound_content(
        channel="linkedin_message",
        subject="Message options",
        body=(
            "Message options\n\n"
            "Option 1: Short\nHi Dana, worth a look?\n\n"
            "Option 2: Medium\nHi Dana, more context.\n\n"
            "Option 3: Direct\nHi Dana, straight to it."
        ),
        structured={
            "linkedin_options": [
                {"label": "Short", "message": "Hi Dana, worth a look?"},
                {"label": "Medium", "message": "Hi Dana, more context."},
            ]
        },
        evidence=evidence,
    )
    assert index_past_two_rows.decision == "review_required"
    assert index_past_two_rows.ungrounded_claims == ("3",)

    no_structured_options = evaluate_outbound_content(
        channel="email",
        subject="Dispatch idea",
        body="Option 2: keep the current vendor.",
        evidence=evidence,
    )
    assert no_structured_options.decision == "review_required"
    assert no_structured_options.ungrounded_claims == ("2",)


def test_extract_claim_numbers_and_find_ungrounded_claims_direct_api() -> None:
    text = "Team raised $1.5M, grew 42%, and wants a 15 min call at 3:30 PM."
    assert extract_claim_numbers(text) == {"$1500000", "42%"}

    ungrounded = find_ungrounded_claims(text, ["Series A of $1,500,000"])
    assert len(ungrounded) == 1
    assert ungrounded[0].raw == "42%"
    assert ungrounded[0].canonical == "42%"
    assert text[ungrounded[0].start : ungrounded[0].end] == "42%"


def test_empty_grounding_context_still_flags_numeric_claims() -> None:
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Quick observation",
        body="Your 3 units could improve 9.5% with a $99 change.",
        evidence={"has_grounding_context": True, "grounded_signal_values": []},
    )

    assert verdict.decision == "review_required"
    assert verdict.ungrounded_claims == ("$99", "3", "9.5%")


def test_grounding_retains_more_than_seven_distinct_signals() -> None:
    signals = [f"{idx * 111} doors" for idx in range(1, 12)]
    verdict = evaluate_outbound_content(
        channel="email",
        subject="Portfolio observation",
        body="Your 999 doors stood out during our review.",
        evidence={"has_grounding_context": True, "grounded_signal_values": signals},
    )

    assert verdict.decision == "passed"
    assert verdict.ungrounded_claims == ()


def test_ungrounded_subject_claim_reports_subject_field_and_exact_span() -> None:
    subject = "Cutting 47% off dispatch lag"
    verdict = evaluate_outbound_content(
        channel="email",
        subject=subject,
        body="Happy to walk through the benchmark.",
        evidence={"has_grounding_context": True, "grounded_signal_values": ["320 units"]},
    )

    assert verdict.decision == "review_required"
    assert verdict.affected_fields == ("subject",)
    assert verdict.ungrounded_claims == ("47%",)
    finding = verdict.findings[0]
    assert finding.field == "subject"
    assert finding.char_start is not None and finding.char_end is not None
    assert subject[finding.char_start : finding.char_end] == "47%"
