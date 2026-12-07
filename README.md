# outbound-claim-guard

**AI-generated outbound emails leak internal prompt headings, XML reasoning tags, unresolved merge tags, and hallucinated metrics directly to customers when teams rely on prompt instructions or LLM judges.**
`outbound-claim-guard` stops prompt leaks and ungrounded numeric claims deterministically with compiled fail-closed regexes, span-based numeric extraction, closed 5-state projections, and an append-only SHA-256 SQLite receipt ledger using only the Python 3.11+ standard library.

[![CI](https://github.com/MarkLernReBar/outbound-claim-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/MarkLernReBar/outbound-claim-guard/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Tests: 109 passed](https://img.shields.io/badge/tests-109%20passed-brightgreen)
![Deps: stdlib only](https://img.shields.io/badge/deps-stdlib%20only-brightgreen)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

![outbound-claim-guard terminal walkthrough](assets/demo.gif)

## Why standard approaches break

Prompt reminders and loose regex filters fail open on phrasing variations, launder fabricated figures through date heuristics, and let copy edits inherit stale approvals.

| Failure mode | What naive setups do | What outbound-claim-guard guarantees mechanically |
| --- | --- | --- |
| Leaked prompts, tags, and source URLs | Ask the generator model not to echo reasoning or citation links, letting `## Insights`, `<internal_reasoning>`, `"proposed_body":`, raw URLs, and `{{first_name}}` ship to recipients. | `LEAK_RULES` and `UNRESOLVED_MERGE_TAG_RE` block every prompt artifact, unresolved tag, and echoed evidence URL with exact character and UTF-8 byte spans, and human review acknowledgements can never clear a `blocked` verdict. |
| Date heuristics laundering fabricated counts | Exclude bare years or month prefixes, so `"marketing 20 doors"`, `"december 40 doors"`, `"may 15"`, and `"In August, 2000 units turned over"` slip past grounding checks as dates. | `NON_CLAIM_NUMBER_CONTEXTS` binds exact month tokens, case-sensitive `May`, days 1 through 31, and closed-class trailing function words (`_NO_COUNTED_NOUN_AFTER`), so any following counted noun fails closed as a numeric claim. |
| Unit swaps and value-wide exclusions | Compare raw digit strings or drop boilerplate values globally, letting `$72` ground `72%`, `$1.5 thousand` ground `$1.5 billion`, or a `"15 min call"` CTA excuse `"15 sites"` elsewhere in the draft. | `extract_claim_spans` excludes boilerplate strictly by span, preserves currency and percent units, canonicalizes scale suffixes (`K`, `M`, `B`, thousand, million, billion) with `Decimal`, and bounds `Option N:` indices to the structured option list length. |
| Post-approval copy or evidence drift | Store a boolean `approved=True` flag on a draft record, so silent edits to the message, underlying evidence, or validator rules ship under an old approval. | `ReceiptLedger` keys immutable SQLite receipts on `SHA-256(canonical_content_sha256, validator_version, canonicalization_version, evidence_sha256, review_acknowledged)` and projects any drift immediately as `stale` with `can_send=False` and `needs_pause=True`. |

## Verify in 30 seconds

Install the package, run all 109 behavioral tests, and run the offline demo with zero API keys and zero network calls.

```bash
pip install -e ".[dev]"
PYTHONPATH=src pytest -q
PYTHONPATH=src python3 examples/demo.py
```

Excerpt from running `PYTHONPATH=src python3 examples/demo.py`:

```text
== 1. Passing grounded outbound email ==
   decision=passed can_send=True ungrounded=[] content_sha256=92f227f628af3917...

== 2. Blocking a hallucinated metric email ==
   default_policy -> decision=review_required can_send=False ungrounded=['20', '2000', '64%']
   strict_policy  -> decision=blocked can_send=False spans=[('2000', 20, 24), ('20', 73, 75), ('64%', 87, 90)]

== 3. Catching leaked prompt heading, XML markup, and unresolved tag ==
   decision=blocked can_send=False reason_codes=['markdown_research_heading', 'prompt_markup_leak', 'raw_source_url', 'serialized_internal_field', 'unresolved_merge_tag']

== 4. Append-only SQLite receipt ledger and stale-receipt invalidation ==
   recorded receipt_key=e1e67247ff39b39a... status=passed can_send=True
   after 1-number edit -> status=stale can_send=False needs_pause=True content_matches=False

ALL DEMOS PASSED (zero network, zero LLM calls).
```

## Architecture and core mechanics

Every outbound draft crosses four deterministic stages before reaching a send gate.

```mermaid
flowchart LR
  M["Outbound Draft + Evidence"] --> P["patterns.py (leak, merge-tag, review rules)"]
  M --> N["numbers.py (span exclusions + Decimal canonicalizer)"]
  P --> E["evaluator.py (SafetyVerdict + canonical SHA-256)"]
  N --> E
  E --> L["ledger.py (append-only SQLite ReceiptLedger)"]
  L --> G["project_safety_status (not_checked, passed, review_required, blocked, stale)"]
```

### 1. Deterministic evaluation (`evaluator.py`)

Evaluate a draft against grounded evidence and inspect exact spans, canonical hashes, and ungrounded numeric claims.

```python
from outbound_claim_guard import evaluate_outbound_content

verdict = evaluate_outbound_content(
    channel="email",
    subject="Scaling past $1.5M",
    body="Saw your team hit $1.5M across 320 units. Open to a 15 min call at 3:30 PM?",
    evidence={
        "has_grounding_context": True,
        "grounded_signal_values": ["$1,500,000 ARR", "320 units"],
    },
)
assert verdict.decision == "passed"
assert verdict.can_send is True
assert verdict.ungrounded_claims == ()
```

Pass `strict_numeric_grounding=True` to escalate ungrounded numeric claims from `review_required` to `blocked`.

### 2. Span-based numeric claim extraction (`numbers.py`)

`extract_claim_numbers` removes durations (`15 min call`), clock times (`3:30 PM`), small boilerplate counts (`2 quick questions`), unambiguous dates, and structured `Option N:` indices strictly within their character spans. Any numeral followed by an open-class counted noun stays a claim.

```python
from outbound_claim_guard import extract_claim_numbers, find_ungrounded_claims

text = "In August, 2000 units turned over while marketing 20 doors at 42% margin."
assert extract_claim_numbers(text) == {"2000", "20", "42%"}

ungrounded = find_ungrounded_claims(text, ["42% annual margin"])
assert [(span.raw, span.start, span.end) for span in ungrounded] == [
    ("2000", 11, 15),
    ("20", 50, 52),
]
```

### 3. Append-only receipt ledger and 5-state projection (`ledger.py`)

`ReceiptLedger` enforces append-only immutability with SQLite `BEFORE UPDATE` and `BEFORE DELETE` triggers. Projection reads compare canonical content, evidence, and validator hashes without re-running regex evaluation.

```python
from outbound_claim_guard import ReceiptLedger

with ReceiptLedger(":memory:") as ledger:
    ledger.validate_and_record(
        message_id="draft-104",
        boundary="generation",
        channel="email",
        subject="Ops idea",
        body="Quick note for teams like yours.",
    )
    assert ledger.can_send(
        message_id="draft-104",
        subject="Ops idea",
        body="Quick note for teams like yours.",
    ) is False

    ledger.validate_and_record(
        message_id="draft-104",
        boundary="manual_approval",
        channel="email",
        subject="Ops idea",
        body="Quick note for teams like yours.",
        actor_type="user",
        actor_id="operator-7",
        review_acknowledged=True,
    )
    assert ledger.can_send(
        message_id="draft-104",
        subject="Ops idea",
        body="Quick note for teams like yours.",
    ) is True
```

Editing a single character of the copy, changing the evidence set, or bumping `validator_version` flips `project(...)` to `stale`, blocks sending, and refuses acknowledgement inheritance.

### 4. CLI usage (`cli.py`)

The CLI returns exit code `0` for `passed`, `2` for `review_required`, `3` for `blocked`, and `1` for malformed input.

```bash
outbound-claim-guard check \
  --subject "Scaling past $1.5M" \
  --body "Saw you reached $1.5M with 42% growth. Open to a 15 min call?" \
  --evidence '["$1,500,000 ARR", "42% growth"]'

cat draft.json | outbound-claim-guard check --input - --strict-numeric-grounding
```

## Repository layout

```text
src/outbound_claim_guard/
  patterns.py   compiled leak rules, review rules, and fail-closed non-claim span regexes
  numbers.py    Decimal numeric canonicalizer, span exclusions, and Option N index bounds
  evaluator.py  canonical bytes, SafetyVerdict, SafetyFinding spans, and 5-state projection
  ledger.py     append-only SQLite ReceiptLedger, exact-byte ack inheritance, and send gates
  cli.py        outbound-claim-guard CLI with JSON, stdin, file, and ledger flags
examples/
  demo.py       offline 4-step demo covering grounded copy, hallucinations, leaks, and staleness
tests/          109 behavioral tests across leaks, numeric edge cases, receipts, and CLI exit codes
```

## Development

Run lint, strict type checking, tests, the offline demo, and a wheel build locally.

```bash
ruff check src tests examples
mypy src --ignore-missing-imports
PYTHONPATH=src pytest -q
PYTHONPATH=src python3 examples/demo.py
pip wheel --no-deps --no-build-isolation -w dist .
```

The package ships `py.typed` (PEP 561) with zero mandatory runtime dependencies.

<!-- PORTFOLIO_STACK_START -->
## Part of the Proof-Carrying Agents stack

This repository belongs to **Layer 2. Zero-secret security, streams, and verified actions** in Mark Lerner's open-source [Proof-Carrying Agents portfolio](https://github.com/MarkLernReBar). Every repository replaces prompt guesswork with a mechanical check you can verify offline.

| Repository | Mechanical guarantee |
| --- | --- |
| **outbound-claim-guard** (this repo) | Zero-LLM fail-closed prompt-leak and span-based numeric claim-grounding firewall for AI outbound copy |
| [crm-effect-dag](https://github.com/MarkLernReBar/crm-effect-dag) | Compile-approve-execute DAG planner for multi-object CRM mutations with leases, schema-tolerant batching, and zero-PII readbacks |
| [agent-mandate-gateway](https://github.com/MarkLernReBar/agent-mandate-gateway) | Bounded autonomous-agent pilot mandates, unforgeable capability gateway, cursor-pinned discovery, and two-phase usage accounting |
| [webhook-floor-auth](https://github.com/MarkLernReBar/webhook-floor-auth) | Zero-dependency downgrade-proof multi-scheme webhook signature verifier with monotonic security floors |
| [federated-tenant-auth-edge](https://github.com/MarkLernReBar/federated-tenant-auth-edge) | Unicode-proven federated SSO domain admission, host-tenant anti-loop pinning, and pure custom-auth MFA state machine |
| [mcp-grant-proxy](https://github.com/MarkLernReBar/mcp-grant-proxy) | Zero-secret multi-tenant stdio MCP proxy with single-use HMAC grants and 3D pre-flight cost reservation |
| [tool-refusal-boundary](https://github.com/MarkLernReBar/tool-refusal-boundary) | Zero-echo structural tool validation refusals and Unicode 15.1 secret admission |
| [agui-replay-ledger](https://github.com/MarkLernReBar/agui-replay-ledger) | HMAC-signed resume cursors and hash-chained SQLite AG-UI stream ledger |
| [django-tenant-outbox](https://github.com/MarkLernReBar/django-tenant-outbox) | Multi-tenant Django outbox with pre-effect authority, two-phase idempotency, DLQ reconciliation, cadence algebra, and RLS reaping |
| [verified-agent-actions](https://github.com/MarkLernReBar/verified-agent-actions) | SHA-256 pinned approved copy and closed-loop destination readback verification |
| [slack-agent-surface](https://github.com/MarkLernReBar/slack-agent-surface) | Zero-dep TypeScript Slack Block Kit validator, double-tap firewall, and session streaming |
| [scene-cue-video](https://github.com/MarkLernReBar/scene-cue-video) | Contract-bound narrated video scene prop resolver, TTS cue alignment, and TypeScript offscreen measurement runtime |

Explore all 6 layers and the complete 50-repository architecture map on the [MarkLernReBar profile](https://github.com/MarkLernReBar).
<!-- PORTFOLIO_STACK_END -->

## License

MIT License. Copyright (c) 2026 Mark Lerner. See [LICENSE](LICENSE).
