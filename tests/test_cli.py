"""Behavioral tests for the outbound-claim-guard CLI and exit codes."""

from __future__ import annotations

import io
import json
from pathlib import Path

from outbound_claim_guard.cli import (
    EXIT_BLOCKED,
    EXIT_ERROR,
    EXIT_PASSED,
    EXIT_REVIEW_REQUIRED,
    main,
)


def _run_cli(
    argv: list[str],
    *,
    stdin_text: str = "",
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = main(argv, stdin=io.StringIO(stdin_text), stdout=stdout, stderr=stderr)
    return code, stdout.getvalue(), stderr.getvalue()


def test_cli_returns_zero_for_passed_grounded_message() -> None:
    code, out, err = _run_cli(
        [
            "check",
            "--subject",
            "Scaling past $1.5M",
            "--body",
            "Saw you hit $1.5M with 42% growth. Open to a 15 min call at 3:30 PM?",
            "--evidence",
            json.dumps(["$1,500,000 ARR", "42% annual growth"]),
        ]
    )

    assert code == EXIT_PASSED
    assert err == ""
    data = json.loads(out)
    assert data["decision"] == "passed"
    assert data["can_send"] is True
    assert data["ungrounded_claims"] == []


def test_cli_returns_exit_code_2_for_review_required() -> None:
    code, out, err = _run_cli(
        [
            "check",
            "--subject",
            "Quick note",
            "--body",
            "Saw your 4,500 units grew 38%.",
            "--evidence",
            json.dumps({"has_grounding_context": True, "grounded_signal_values": ["320 units"]}),
        ]
    )

    assert code == EXIT_REVIEW_REQUIRED
    assert err == ""
    data = json.loads(out)
    assert data["decision"] == "review_required"
    assert data["ungrounded_claims"] == ["38%", "4500"]


def test_cli_returns_exit_code_3_for_blocked_leak_or_strict_grounding() -> None:
    leak_code, leak_out, _ = _run_cli(
        [
            "check",
            "--subject",
            "Hello",
            "--body",
            "## Insights\n<internal_reasoning>pick angle</internal_reasoning>",
        ]
    )
    strict_code, strict_out, _ = _run_cli(
        [
            "check",
            "--subject",
            "Hello",
            "--body",
            "You manage 2000 units.",
            "--evidence",
            json.dumps(["320 units"]),
            "--strict-numeric-grounding",
        ]
    )

    assert leak_code == EXIT_BLOCKED
    assert "markdown_research_heading" in json.loads(leak_out)["reason_codes"]
    assert strict_code == EXIT_BLOCKED
    assert json.loads(strict_out)["decision"] == "blocked"


def test_cli_reads_json_payload_from_stdin_and_file(tmp_path: Path) -> None:
    stdin_payload = json.dumps(
        {
            "channel": "email",
            "subject": "Dispatch note",
            "body": "Saw your 780 units.",
            "evidence": {"grounded_signal_values": ["780 units"]},
        }
    )
    stdin_code, stdin_out, _ = _run_cli(["check", "--input", "-"], stdin_text=stdin_payload)
    assert stdin_code == EXIT_PASSED
    assert json.loads(stdin_out)["decision"] == "passed"

    input_file = tmp_path / "draft.json"
    input_file.write_text(
        json.dumps(
            {
                "channel": "email",
                "subject": "Hi {{first_name}}",
                "body": "Checking in.",
            }
        ),
        encoding="utf-8",
    )
    file_code, file_out, _ = _run_cli(["check", "--input", str(input_file), "--format", "text"])
    assert file_code == EXIT_BLOCKED
    assert "decision: blocked" in file_out
    assert "unresolved_merge_tag" in file_out


def test_cli_records_and_acknowledges_in_sqlite_ledger(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_ledger.sqlite3"
    evidence_file = tmp_path / "evidence.json"
    evidence_file.write_text(json.dumps(["780 units"]), encoding="utf-8")

    review_code, review_out, _ = _run_cli(
        [
            "check",
            "--subject",
            "Growth note",
            "--body",
            "Quick note for teams like yours managing 780 units.",
            "--evidence",
            str(evidence_file),
            "--ledger",
            str(db_path),
            "--message-id",
            "draft-42",
        ]
    )
    assert review_code == EXIT_REVIEW_REQUIRED
    assert json.loads(review_out)["review_acknowledged"] is False

    ack_code, ack_out, _ = _run_cli(
        [
            "check",
            "--subject",
            "Growth note",
            "--body",
            "Quick note for teams like yours managing 780 units.",
            "--evidence",
            str(evidence_file),
            "--ledger",
            str(db_path),
            "--message-id",
            "draft-42",
            "--acknowledge",
            "--actor-id",
            "rev-1",
        ]
    )
    assert ack_code == EXIT_PASSED
    ack_data = json.loads(ack_out)
    assert ack_data["decision"] == "passed"
    assert ack_data["review_acknowledged"] is True


def test_cli_returns_exit_code_1_on_malformed_json() -> None:
    code, _, err = _run_cli(["check", "--subject", "Hi", "--body", "Hello", "--evidence", "{bad"])
    assert code == EXIT_ERROR
    assert "error:" in err
