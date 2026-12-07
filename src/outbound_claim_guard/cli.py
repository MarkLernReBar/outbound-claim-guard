"""Command-line interface for outbound-claim-guard."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from outbound_claim_guard.evaluator import evaluate_outbound_content
from outbound_claim_guard.ledger import ReceiptLedger

EXIT_PASSED = 0
EXIT_ERROR = 1
EXIT_REVIEW_REQUIRED = 2
EXIT_BLOCKED = 3

_DECISION_EXIT_CODES = {
    "passed": EXIT_PASSED,
    "review_required": EXIT_REVIEW_REQUIRED,
    "blocked": EXIT_BLOCKED,
}


def _load_json_arg(raw: str) -> Any:
    text = raw.strip()
    if text.startswith("@"):
        return json.loads(Path(text[1:]).read_text(encoding="utf-8"))
    candidate_path = Path(text)
    if candidate_path.is_file():
        return json.loads(candidate_path.read_text(encoding="utf-8"))
    return json.loads(text)


def _normalize_evidence_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        return {
            "has_grounding_context": True,
            "grounded_signal_values": [str(item) for item in raw],
        }
    raise ValueError("Evidence JSON must be an object or a list of grounded signal strings.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="outbound-claim-guard",
        description="Deterministic prompt-leak and numeric claim-grounding firewall.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser(
        "check",
        help="Evaluate a message; exit 0 (passed), 2 (review_required), or 3 (blocked).",
    )
    check.add_argument("--input", default=None, help="JSON payload file path or '-' for stdin.")
    check.add_argument("--channel", default=None, help="Outbound channel (default: email).")
    check.add_argument("--subject", default=None, help="Outbound message subject.")
    check.add_argument("--body", default=None, help="Outbound message body.")
    check.add_argument("--body-file", default=None, help="Read outbound message body from file.")
    check.add_argument(
        "--structured",
        default=None,
        help="Structured payload as JSON string, file path, or @file.json.",
    )
    check.add_argument(
        "--evidence",
        default=None,
        help="Grounding evidence as JSON object/array, file path, or @file.json.",
    )
    check.add_argument(
        "--allow-merge-tags",
        action="store_true",
        default=None,
        help="Allow unresolved {{merge_tags}} in copy.",
    )
    check.add_argument(
        "--strict-numeric-grounding",
        action="store_true",
        default=None,
        help="Treat ungrounded numeric claims as blocked instead of review_required.",
    )
    check.add_argument("--ledger", default=None, help="Optional SQLite ledger file path.")
    check.add_argument("--message-id", default=None, help="Message ID when recording to --ledger.")
    check.add_argument("--boundary", default="cli_check", help="Boundary label for --ledger.")
    check.add_argument(
        "--acknowledge",
        action="store_true",
        default=False,
        help="Acknowledge review_required findings as a human actor when recording to --ledger.",
    )
    check.add_argument("--actor-id", default="", help="Human actor ID for --acknowledge.")
    check.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format (default: json).",
    )
    return parser


def _format_text_output(payload: dict[str, Any]) -> str:
    lines = [
        f"decision: {payload['decision']}",
        f"can_send: {payload['can_send']}",
        f"content_sha256: {payload['canonical_content_sha256']}",
        f"evidence_sha256: {payload['evidence_sha256']}",
    ]
    if payload["reason_codes"]:
        lines.append(f"reason_codes: {', '.join(payload['reason_codes'])}")
    if payload.get("ungrounded_claims"):
        lines.append(f"ungrounded_claims: {', '.join(payload['ungrounded_claims'])}")
    for finding in payload.get("findings", ()):
        span = ""
        if finding.get("char_start") is not None:
            span = f" [{finding['char_start']}:{finding['char_end']}]"
        lines.append(
            f"- [{finding['severity']}] {finding['rule_id']} ({finding['field']}{span}): "
            f"{finding['message']}"
        )
    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr

    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_ERROR
        return code

    if args.command != "check":
        print(f"Unsupported command: {args.command}", file=err_stream)
        return EXIT_ERROR

    try:
        payload: dict[str, Any] = {}
        if args.input is not None:
            raw_text = (
                in_stream.read()
                if args.input == "-"
                else Path(args.input).read_text(encoding="utf-8")
            )
            loaded = json.loads(raw_text)
            if not isinstance(loaded, dict):
                raise ValueError("--input JSON must be an object.")
            payload.update(loaded)

        channel = args.channel if args.channel is not None else payload.get("channel", "email")
        subject = args.subject if args.subject is not None else payload.get("subject", "")
        if args.body_file is not None:
            body = Path(args.body_file).read_text(encoding="utf-8")
        elif args.body is not None:
            body = args.body
        else:
            body = payload.get("body", "")

        structured = (
            _load_json_arg(args.structured)
            if args.structured is not None
            else payload.get("structured")
        )
        if args.evidence is not None:
            evidence: dict[str, Any] | None = _normalize_evidence_payload(
                _load_json_arg(args.evidence)
            )
        elif "evidence" in payload and payload["evidence"] is not None:
            evidence = _normalize_evidence_payload(payload["evidence"])
        else:
            evidence = None

        allow_merge_tags = (
            bool(args.allow_merge_tags)
            if args.allow_merge_tags is not None
            else bool(payload.get("allow_merge_tags", False))
        )
        strict_numeric_grounding = (
            bool(args.strict_numeric_grounding)
            if args.strict_numeric_grounding is not None
            else bool(payload.get("strict_numeric_grounding", False))
        )

        if args.ledger:
            message_id = args.message_id or payload.get("message_id")
            if not message_id:
                raise ValueError("--message-id is required when --ledger is specified.")
            with ReceiptLedger(args.ledger) as ledger:
                receipt = ledger.validate_and_record(
                    message_id=str(message_id),
                    boundary=args.boundary,
                    channel=channel,
                    subject=subject,
                    body=body,
                    structured=structured,
                    evidence=evidence,
                    allow_merge_tags=allow_merge_tags,
                    strict_numeric_grounding=strict_numeric_grounding,
                    review_acknowledged=bool(args.acknowledge),
                    actor_type="user" if args.acknowledge else "system",
                    actor_id=args.actor_id,
                )
            output_payload = receipt.to_dict()
            decision = receipt.decision
        else:
            verdict = evaluate_outbound_content(
                channel=channel,
                subject=subject,
                body=body,
                structured=structured,
                allow_merge_tags=allow_merge_tags,
                evidence=evidence,
                strict_numeric_grounding=strict_numeric_grounding,
            )
            output_payload = verdict.to_dict()
            decision = verdict.decision
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=err_stream)
        return EXIT_ERROR

    if args.format == "text":
        print(_format_text_output(output_payload), file=out_stream)
    else:
        print(json.dumps(output_payload, indent=2, sort_keys=True), file=out_stream)

    return _DECISION_EXIT_CODES[decision]


if __name__ == "__main__":
    raise SystemExit(main())
