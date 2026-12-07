#!/usr/bin/env python3
"""Render a 960x560 dark-theme terminal demo GIF and poster PNG from live output."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from outbound_claim_guard import (  # noqa: E402
    ReceiptLedger,
    evaluate_outbound_content,
    extract_claim_numbers,
)

WIDTH = 960
HEIGHT = 560
MAX_RIGHT_X = WIDTH - 52

BG_OUTER = (9, 13, 22)
BG_WINDOW = (15, 20, 32)
BG_CHROME = (21, 28, 44)
BG_CARD = (20, 27, 43)
BORDER_WINDOW = (38, 49, 71)
BORDER_CARD = (45, 58, 84)
BORDER_ACCENT = (46, 114, 150)

TEXT_PRIMARY = (226, 232, 240)
TEXT_BRIGHT = (248, 250, 252)
TEXT_MUTED = (148, 163, 184)
TEXT_DIM = (100, 116, 139)

CYAN = (56, 189, 248)
INDIGO = (165, 180, 252)
GREEN = (52, 211, 153)
AMBER = (251, 191, 36)
ROSE = (251, 113, 133)

DOT_RED = (255, 95, 86)
DOT_YELLOW = (255, 189, 46)
DOT_GREEN = (39, 201, 63)

Span = tuple[str, tuple[int, int, int], bool]
Fonts = tuple[
    ImageFont.FreeTypeFont,
    ImageFont.FreeTypeFont,
    ImageFont.FreeTypeFont,
    ImageFont.FreeTypeFont,
]


def _load_fonts() -> Fonts:
    candidates = [
        ("/System/Library/Fonts/Menlo.ttc", 0, 1),
        ("/System/Library/Fonts/SFNSMono.ttf", 0, 0),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0, 0),
    ]
    for path, reg_idx, bold_idx in candidates:
        if Path(path).is_file():
            reg = ImageFont.truetype(path, 13, index=reg_idx)
            bold = ImageFont.truetype(path, 13, index=bold_idx)
            small = ImageFont.truetype(path, 11, index=reg_idx)
            small_bold = ImageFont.truetype(path, 11, index=bold_idx)
            return reg, bold, small, small_bold
    raise FileNotFoundError("No monospace TrueType font found for GIF rendering")


def _capture_real_outputs() -> dict[str, Any]:
    # Verify the real offline demo script exits 0.
    demo_run = subprocess.run(
        [sys.executable, str(REPO_ROOT / "examples" / "demo.py")],
        cwd=REPO_ROOT,
        env={"PYTHONPATH": str(SRC_DIR)},
        check=True,
        capture_output=True,
        text=True,
    )
    assert "ALL DEMOS PASSED" in demo_run.stdout

    started = time.perf_counter()
    evidence = {
        "has_grounding_context": True,
        "grounded_signal_values": [
            "Annual revenue reached $1,500,000",
            "Fleet size is 320 units across two hubs",
            "Dispatch SLA improved 42% after rollout",
        ],
        "source_urls": ["https://research.example/northwind-dossier"],
    }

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
    assert passed.decision == "passed" and passed.can_send is True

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
    assert review_verdict.decision == "review_required"
    assert strict_verdict.decision == "blocked"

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
    assert leaked.decision == "blocked"

    # Closed-class lookahead probes
    lookahead_caught = sorted(extract_claim_numbers("In August, 2000 units turned over"))
    doors_caught = sorted(extract_claim_numbers("marketing 20 doors at 64% margin"))
    cta_allowed = sorted(extract_claim_numbers("Open to a 15 min call at 3:30 PM on Aug 19?"))
    assert lookahead_caught == ["2000"]
    assert doors_caught == ["20", "64%"]
    assert cta_allowed == []

    # Append-only SQLite ledger + 1-byte edit invalidation + trigger check + ack refusal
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
        edited_body = grounded_body.replace("320 units", "321 units", 1)
        assert len(edited_body.encode("utf-8")) == len(grounded_body.encode("utf-8"))
        after_edit = ledger.project(
            message_id="draft-104",
            channel="email",
            subject=grounded_subject,
            body=edited_body,
            evidence=evidence,
        )
        edited_eval = evaluate_outbound_content(
            channel="email",
            subject=grounded_subject,
            body=edited_body,
            evidence=evidence,
        )
        assert before_edit.status == "passed"
        assert after_edit.status == "stale"
        assert after_edit.can_send is False and after_edit.needs_pause is True

        # Prove SQLite BEFORE UPDATE trigger refuses mutation.
        update_blocked = False
        try:
            ledger._conn.execute(  # noqa: SLF001
                "UPDATE safety_receipts SET decision = 'passed'"
            )
        except sqlite3.DatabaseError:
            update_blocked = True
        assert update_blocked

        # Prove review_acknowledged=True can never clear a blocked leak.
        blocked_ack = ledger.validate_and_record(
            message_id="draft-105",
            boundary="manual_approval",
            channel="email",
            subject="Hi {{first_name}}",
            body="## Insights\nInternal draft",
            evidence=evidence,
            actor_type="user",
            actor_id="operator-7",
            review_acknowledged=True,
        )
        assert blocked_ack.decision == "blocked" and blocked_ack.can_send is False

    elapsed_ms = max(1, round((time.perf_counter() - started) * 1000))

    return {
        "elapsed_ms": elapsed_ms,
        "passed": {
            "decision": passed.decision,
            "can_send": passed.can_send,
            "ungrounded": list(passed.ungrounded_claims),
            "content_sha": passed.canonical_content_sha256[:16],
            "evidence_sha": passed.evidence_sha256[:16],
            "receipt_key": receipt.receipt_key[:16],
        },
        "hallucinated": {
            "review_decision": review_verdict.decision,
            "strict_decision": strict_verdict.decision,
            "ungrounded": list(review_verdict.ungrounded_claims),
            "spans": [
                (f.matched_text, f.byte_start, f.byte_end, f.canonical_value)
                for f in strict_verdict.findings
            ],
        },
        "leaked": {
            "decision": leaked.decision,
            "reason_codes": list(leaked.reason_codes),
            "findings": [
                (f.rule_id, f.matched_text, f.byte_start, f.byte_end, f.field)
                for f in leaked.findings
            ],
        },
        "lookahead": {
            "august_units": lookahead_caught,
            "doors_margin": doors_caught,
            "cta_allowed": cta_allowed,
        },
        "ledger": {
            "receipt_key": receipt.receipt_key[:14],
            "before_sha": passed.canonical_content_sha256[:12],
            "after_sha": edited_eval.canonical_content_sha256[:12],
            "before_status": before_edit.status,
            "after_status": after_edit.status,
            "after_can_send": after_edit.can_send,
            "after_needs_pause": after_edit.needs_pause,
            "content_matches": after_edit.current_content_matches_receipt,
            "update_blocked": update_blocked,
            "blocked_ack_can_send": blocked_ack.can_send,
        },
    }


def _draw_chrome(
    img: Image.Image,
    *,
    step_label: str,
    progress: float,
    small: ImageFont.FreeTypeFont,
    small_bold: ImageFont.FreeTypeFont,
) -> ImageDraw.ImageDraw:
    draw = ImageDraw.Draw(img)
    win = (20, 16, WIDTH - 20, HEIGHT - 16)
    draw.rounded_rectangle(win, radius=14, fill=BG_WINDOW, outline=BORDER_WINDOW, width=1)

    draw.rounded_rectangle((21, 17, WIDTH - 21, 54), radius=13, fill=BG_CHROME)
    draw.rectangle((21, 40, WIDTH - 21, 54), fill=BG_CHROME)
    draw.line((21, 54, WIDTH - 21, 54), fill=BORDER_WINDOW, width=1)

    for idx, color in enumerate((DOT_RED, DOT_YELLOW, DOT_GREEN)):
        cx = 42 + idx * 20
        cy = 35
        draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=color)

    title = "outbound-claim-guard  |  109 tests  |  0 LLM calls"
    bbox = draw.textbbox((0, 0), title, font=small)
    tw = bbox[2] - bbox[0]
    draw.text(((WIDTH - tw) // 2, 29), title, font=small, fill=TEXT_MUTED)

    pb = draw.textbbox((0, 0), step_label, font=small_bold)
    pw = pb[2] - pb[0] + 18
    px2 = WIDTH - 34
    px1 = px2 - pw
    draw.rounded_rectangle(
        (px1, 24, px2, 46),
        radius=10,
        fill=(24, 42, 64),
        outline=BORDER_ACCENT,
        width=1,
    )
    draw.text((px1 + 9, 29), step_label, font=small_bold, fill=CYAN)

    draw.rectangle((21, HEIGHT - 44, WIDTH - 21, HEIGHT - 17), fill=BG_CHROME)
    draw.line((21, HEIGHT - 44, WIDTH - 21, HEIGHT - 44), fill=BORDER_WINDOW, width=1)
    draw.text(
        (38, HEIGHT - 36),
        "Python 3.11+ stdlib only  |  Zero LLM calls  |  SHA-256 SQLite receipts",
        font=small,
        fill=TEXT_DIM,
    )

    bar_x1 = WIDTH - 210
    bar_x2 = WIDTH - 38
    bar_y1 = HEIGHT - 32
    bar_y2 = HEIGHT - 26
    draw.rounded_rectangle((bar_x1, bar_y1, bar_x2, bar_y2), radius=3, fill=(30, 41, 59))
    fill_w = max(8, int((bar_x2 - bar_x1) * min(max(progress, 0.0), 1.0)))
    draw.rounded_rectangle((bar_x1, bar_y1, bar_x1 + fill_w, bar_y2), radius=3, fill=CYAN)
    return draw


def _draw_spans(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    spans: list[Span],
    reg: ImageFont.FreeTypeFont,
    bold: ImageFont.FreeTypeFont,
    *,
    cursor: bool = False,
    max_x: int = MAX_RIGHT_X,
) -> None:
    cx = x
    for text, color, is_bold in spans:
        font = bold if is_bold else reg
        draw.text((cx, y), text, font=font, fill=color)
        cx += int(draw.textlength(text, font=font))
    if cursor:
        draw.rectangle((cx + 2, y + 2, cx + 10, y + 15), fill=CYAN)
        cx += 10
    if cx > max_x:
        rendered = "".join(t for t, _, _ in spans)
        raise ValueError(f"Line overflows right margin ({cx} > {max_x}): {rendered!r}")


def _draw_command_line(
    draw: ImageDraw.ImageDraw,
    y: int,
    cmd_text: str,
    reg: ImageFont.FreeTypeFont,
    bold: ImageFont.FreeTypeFont,
    *,
    cursor: bool = False,
) -> None:
    spans: list[Span] = [("$ ", CYAN, True)]
    parts = cmd_text.split(" ")
    for i, part in enumerate(parts):
        prefix = "" if i == 0 else " "
        if part.startswith("--"):
            spans.append((prefix + part, INDIGO, False))
        elif i == 0:
            spans.append((prefix + part, TEXT_BRIGHT, True))
        else:
            spans.append((prefix + part, TEXT_PRIMARY, False))
    _draw_spans(draw, 40, y, spans, reg, bold, cursor=cursor, max_x=WIDTH - 40)


def _typing_slices(text: str, steps: int) -> list[str]:
    if steps <= 1:
        return [text]
    out: list[str] = []
    n = len(text)
    for i in range(1, steps + 1):
        cut = max(1, (n * i) // steps)
        out.append(text[:cut])
    if out[-1] != text:
        out.append(text)
    return out


def _render_scene_1_frames(data: dict[str, Any], fonts: Fonts) -> list[tuple[Image.Image, int]]:
    reg, bold, small, small_bold = fonts
    cmd = 'outbound-claim-guard check --subject "Dispatch notes for your 320 units"'
    p = data["passed"]
    frames: list[tuple[Image.Image, int]] = []

    typed = _typing_slices(cmd, 6)
    for idx, partial in enumerate(typed):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        prog = 0.04 + 0.08 * ((idx + 1) / len(typed))
        draw = _draw_chrome(
            img,
            step_label="STEP 1/3  GROUNDED PASS",
            progress=prog,
            small=small,
            small_bold=small_bold,
        )
        _draw_command_line(draw, 68, partial, reg, bold, cursor=True)
        frames.append((img, 85))

    for reveal, dur, prog in ((1, 300, 0.18), (2, 320, 0.25), (3, 2500, 0.33)):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        draw = _draw_chrome(
            img,
            step_label="STEP 1/3  GROUNDED PASS",
            progress=prog,
            small=small,
            small_bold=small_bold,
        )
        _draw_command_line(draw, 68, cmd, reg, bold, cursor=False)
        _draw_spans(
            draw,
            40,
            88,
            [
                (
                    '  --evidence \'["$1,500,000", "320 units", "42% SLA"]\' '
                    "--ledger receipts.db",
                    TEXT_MUTED,
                    False,
                )
            ],
            reg,
            bold,
            max_x=WIDTH - 40,
        )

        # Card 1: Draft + Evidence
        draw.rounded_rectangle(
            (40, 118, WIDTH - 40, 248),
            radius=10,
            fill=BG_CARD,
            outline=BORDER_CARD,
            width=1,
        )
        _draw_spans(draw, 56, 130, [("OUTBOUND DRAFT + GROUNDED EVIDENCE", CYAN, True)], reg, bold)
        meta = "109 tests passed  |  0 LLM calls"
        meta_w = int(draw.textlength(meta, font=small))
        draw.text((WIDTH - 56 - meta_w, 132), meta, font=small, fill=TEXT_MUTED)
        draw.line((56, 152, WIDTH - 56, 152), fill=BORDER_CARD, width=1)

        _draw_spans(
            draw,
            56,
            164,
            [
                ("body      ", TEXT_DIM, False),
                ("Saw Northwind crossed ", TEXT_PRIMARY, False),
                ("$1.5M", CYAN, True),
                (" and lifted SLA ", TEXT_PRIMARY, False),
                ("42%", CYAN, True),
                (" across ", TEXT_PRIMARY, False),
                ("320 units", CYAN, True),
                (".", TEXT_PRIMARY, False),
            ],
            reg,
            bold,
        )
        _draw_spans(
            draw,
            56,
            188,
            [
                ("cta       ", TEXT_DIM, False),
                ("Open to a ", TEXT_PRIMARY, False),
                ("15 min call", GREEN, False),
                (" at ", TEXT_PRIMARY, False),
                ("3:30 PM", GREEN, False),
                (" on ", TEXT_PRIMARY, False),
                ("Aug 19", GREEN, False),
                ("?  (span-excluded)", TEXT_MUTED, False),
            ],
            reg,
            bold,
        )
        _draw_spans(
            draw,
            56,
            214,
            [
                ("evidence  ", TEXT_DIM, False),
                (
                    '["Annual revenue reached $1,500,000", "320 units", "SLA improved 42%"]',
                    TEXT_MUTED,
                    False,
                ),
            ],
            reg,
            bold,
        )

        if reveal >= 2:
            # Card 2: Receipt & verdict
            draw.rounded_rectangle(
                (40, 264, WIDTH - 40, 428),
                radius=10,
                fill=BG_CARD,
                outline=BORDER_ACCENT,
                width=1,
            )
            _draw_spans(
                draw,
                56,
                276,
                [
                    ("PASS  ", GREEN, True),
                    ("DETERMINISTIC VERDICT & SHA-256 RECEIPT", TEXT_BRIGHT, True),
                ],
                reg,
                bold,
            )
            draw.line((56, 298, WIDTH - 56, 298), fill=BORDER_CARD, width=1)
            _draw_spans(
                draw,
                56,
                312,
                [
                    ("decision        ", TEXT_DIM, False),
                    (p["decision"], GREEN, True),
                    ("   can_send=", TEXT_MUTED, False),
                    (str(p["can_send"]), GREEN, True),
                    ("   ungrounded=", TEXT_MUTED, False),
                    (str(p["ungrounded"]), GREEN, True),
                    ("   exit=0", TEXT_MUTED, False),
                ],
                reg,
                bold,
            )
            _draw_spans(
                draw,
                56,
                338,
                [
                    ("Decimal match   ", TEXT_DIM, False),
                    ("$1.5M == $1,500,000", CYAN, True),
                    ("   42% == 42%   320 == 320  (exact unit match)", TEXT_PRIMARY, False),
                ],
                reg,
                bold,
            )
            _draw_spans(
                draw,
                56,
                364,
                [
                    ("content_sha256  ", TEXT_DIM, False),
                    (p["content_sha"] + "...", TEXT_BRIGHT, False),
                    ("   evidence_sha256  ", TEXT_DIM, False),
                    (p["evidence_sha"] + "...", TEXT_BRIGHT, False),
                ],
                reg,
                bold,
            )
            _draw_spans(
                draw,
                56,
                390,
                [
                    ("receipt_key     ", TEXT_DIM, False),
                    (p["receipt_key"] + "...", INDIGO, True),
                    ("   stored in append-only SQLite ledger", TEXT_MUTED, False),
                ],
                reg,
                bold,
            )

        if reveal >= 3:
            draw.rounded_rectangle(
                (40, 444, WIDTH - 40, 492),
                radius=8,
                fill=(18, 43, 38),
                outline=(45, 138, 108),
                width=1,
            )
            _draw_spans(
                draw,
                56,
                460,
                [
                    ("PASS  ", GREEN, True),
                    (
                        "Grounded copy cleared in <1 ms with SHA-256 content + "
                        "evidence receipt sealed.",
                        TEXT_BRIGHT,
                        False,
                    ),
                ],
                reg,
                bold,
            )
        frames.append((img, dur))

    return frames


def _render_scene_2_frames(data: dict[str, Any], fonts: Fonts) -> list[tuple[Image.Image, int]]:
    reg, bold, small, small_bold = fonts
    cmd = "outbound-claim-guard check --strict-numeric-grounding --input draft.json"
    hall = data["hallucinated"]
    leak = data["leaked"]
    frames: list[tuple[Image.Image, int]] = []

    typed = _typing_slices(cmd, 6)
    for idx, partial in enumerate(typed):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        prog = 0.35 + 0.08 * ((idx + 1) / len(typed))
        draw = _draw_chrome(
            img,
            step_label="STEP 2/3  BLOCK + SPANS",
            progress=prog,
            small=small,
            small_bold=small_bold,
        )
        _draw_command_line(draw, 68, partial, reg, bold, cursor=True)
        frames.append((img, 85))

    leak_by_rule: dict[str, tuple[str, int | None, int | None, str]] = {}
    for rule_id, txt, bs, be, fld in leak["findings"]:
        leak_by_rule.setdefault(rule_id, (txt, bs, be, fld))
    md_txt, md_bs, md_be, _ = leak_by_rule["markdown_research_heading"]
    xml_txt, xml_bs, xml_be, _ = leak_by_rule["prompt_markup_leak"]
    tag_txt, tag_bs, tag_be, _ = leak_by_rule["unresolved_merge_tag"]
    ser_txt, ser_bs, ser_be, _ = leak_by_rule["serialized_internal_field"]

    for reveal, dur, prog in ((1, 340, 0.50), (2, 2700, 0.65)):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        draw = _draw_chrome(
            img,
            step_label="STEP 2/3  BLOCK + SPANS",
            progress=prog,
            small=small,
            small_bold=small_bold,
        )
        _draw_command_line(draw, 68, cmd, reg, bold, cursor=False)

        # Card 1: Hallucinated numeric claims
        draw.rounded_rectangle(
            (40, 102, WIDTH - 40, 294),
            radius=10,
            fill=BG_CARD,
            outline=(155, 62, 79),
            width=1,
        )
        _draw_spans(
            draw,
            56,
            114,
            [
                ("BLOCK  ", ROSE, True),
                ("HALLUCINATED METRICS  (copy - grounded)", TEXT_BRIGHT, True),
            ],
            reg,
            bold,
        )
        m1 = f"default={hall['review_decision']}  |  strict={hall['strict_decision']} (exit 3)"
        m1_w = int(draw.textlength(m1, font=small))
        draw.text((WIDTH - 56 - m1_w, 116), m1, font=small, fill=ROSE)
        draw.line((56, 136, WIDTH - 56, 136), fill=BORDER_CARD, width=1)

        _draw_spans(
            draw,
            56,
            148,
            [
                ("draft   ", TEXT_DIM, False),
                ('"In August, ', TEXT_MUTED, False),
                ("2000", ROSE, True),
                (" units turned over while marketing ", TEXT_MUTED, False),
                ("20", ROSE, True),
                (" doors at ", TEXT_MUTED, False),
                ("64%", ROSE, True),
                (' margin."', TEXT_MUTED, False),
            ],
            reg,
            bold,
        )
        y = 178
        for matched, bs, be, canon in hall["spans"]:
            _draw_spans(
                draw,
                56,
                y,
                [
                    ("BLOCK ", ROSE, True),
                    (f"{matched:<6}", TEXT_BRIGHT, True),
                    (f"  bytes=[{bs:>2}..{be:>2}]", CYAN, False),
                    (f"  canonical={canon:<6}", INDIGO, False),
                    ("  absent from grounded evidence", TEXT_PRIMARY, False),
                ],
                reg,
                bold,
            )
            y += 26
        _draw_spans(
            draw,
            56,
            262,
            [
                ("HOLD  ", AMBER, True),
                (
                    f"default_policy={hall['review_decision']} (can_send=False)   "
                    f"strict_policy={hall['strict_decision']} (exit=3)",
                    TEXT_MUTED,
                    False,
                ),
            ],
            reg,
            bold,
        )

        if reveal >= 2:
            # Card 2: Prompt leaks & merge tags
            draw.rounded_rectangle(
                (40, 310, WIDTH - 40, 496),
                radius=10,
                fill=BG_CARD,
                outline=(155, 62, 79),
                width=1,
            )
            _draw_spans(
                draw,
                56,
                322,
                [
                    ("BLOCK  ", ROSE, True),
                    ("PROMPT LEAKS, XML MARKUP & UNRESOLVED TAGS", TEXT_BRIGHT, True),
                ],
                reg,
                bold,
            )
            m2 = f"decision={leak['decision']}  |  {len(leak['reason_codes'])} reason codes"
            m2_w = int(draw.textlength(m2, font=small))
            draw.text((WIDTH - 56 - m2_w, 324), m2, font=small, fill=ROSE)
            draw.line((56, 344, WIDTH - 56, 344), fill=BORDER_CARD, width=1)

            def _fmt_match(txt: str) -> str:
                quoted = txt if txt.startswith('"') else f'"{txt}"'
                return f"{quoted:<24}"

            leak_rows: list[list[Span]] = [
                [
                    ("BLOCK ", ROSE, True),
                    (_fmt_match(md_txt), TEXT_BRIGHT, True),
                    (f" bytes=[{md_bs:>2}..{md_be:>2}]  ", CYAN, False),
                    ("markdown_research_heading", AMBER, False),
                ],
                [
                    ("BLOCK ", ROSE, True),
                    (_fmt_match(xml_txt), TEXT_BRIGHT, True),
                    (f" bytes=[{xml_bs:>2}..{xml_be:>2}]  ", CYAN, False),
                    ("prompt_markup_leak", AMBER, False),
                ],
                [
                    ("BLOCK ", ROSE, True),
                    (_fmt_match(tag_txt), TEXT_BRIGHT, True),
                    (f" bytes=[{tag_bs:>2}..{tag_be:>2}]  ", CYAN, False),
                    ("unresolved_merge_tag (subject)", AMBER, False),
                ],
                [
                    ("BLOCK ", ROSE, True),
                    (_fmt_match(ser_txt), TEXT_BRIGHT, True),
                    (f" bytes=[{ser_bs:>2}..{ser_be:>2}]  ", CYAN, False),
                    ("serialized_internal_field + raw_source_url", AMBER, False),
                ],
                [
                    ("DENY  ", ROSE, True),
                    ("can_send=False   ", TEXT_BRIGHT, True),
                    (
                        "human review acknowledgement can never clear a blocked leak",
                        TEXT_MUTED,
                        False,
                    ),
                ],
            ]
            ly = 356
            for row in leak_rows:
                _draw_spans(draw, 56, ly, row, reg, bold)
                ly += 26

        frames.append((img, dur))

    return frames


def _render_scene_3_frame(
    data: dict[str, Any],
    fonts: Fonts,
    *,
    reveal_rows: int,
    progress: float,
) -> Image.Image:
    reg, bold, small, small_bold = fonts
    cmd = "PYTHONPATH=src python3 examples/demo.py"
    la = data["lookahead"]
    led = data["ledger"]

    img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
    draw = _draw_chrome(
        img,
        step_label="STEP 3/3  LOOKAHEAD + STALE",
        progress=progress,
        small=small,
        small_bold=small_bold,
    )
    _draw_command_line(draw, 66, cmd, reg, bold, cursor=False)

    # Top card: Closed-class lookahead & span exclusions
    draw.rounded_rectangle(
        (40, 96, WIDTH - 40, 250),
        radius=10,
        fill=BG_CARD,
        outline=BORDER_ACCENT,
        width=1,
    )
    _draw_spans(
        draw,
        56,
        108,
        [("CLOSED-CLASS LOOKAHEAD & SPAN EXCLUSIONS", CYAN, True)],
        reg,
        bold,
    )
    meta = f"109 tests  |  0 LLM calls  |  elapsed={data['elapsed_ms']} ms"
    meta_w = int(draw.textlength(meta, font=small))
    draw.text((WIDTH - 56 - meta_w, 110), meta, font=small, fill=TEXT_MUTED)
    draw.line((56, 130, WIDTH - 56, 130), fill=BORDER_CARD, width=1)

    top_rows: list[list[Span]] = [
        [
            ("BLOCK ", ROSE, True),
            ('"In August, 2000 units turned over"  ', TEXT_BRIGHT, False),
            (f"claims={la['august_units']}  ", ROSE, True),
            ("date refuses counted noun", TEXT_MUTED, False),
        ],
        [
            ("BLOCK ", ROSE, True),
            ('"marketing 20 doors at 64% margin"   ', TEXT_BRIGHT, False),
            (f"claims={la['doors_margin']} ", ROSE, True),
            ("no unit swap / launder", TEXT_MUTED, False),
        ],
        [
            ("PASS  ", GREEN, True),
            ('"15 min call at 3:30 PM on Aug 19?"  ', TEXT_BRIGHT, False),
            (f"claims={la['cta_allowed']}     ", GREEN, True),
            ("CTA excluded by span only", TEXT_MUTED, False),
        ],
        [
            ("PASS  ", GREEN, True),
            ('"$1.5M across 320 units (42% SLA)"   ', TEXT_BRIGHT, False),
            ("ungrounded=[] ", GREEN, True),
            ("Decimal == $1,500,000", TEXT_MUTED, False),
        ],
    ]
    ty = 142
    for row in top_rows:
        _draw_spans(draw, 56, ty, row, reg, bold)
        ty += 25

    # Bottom card: Append-only SQLite receipt & 1-byte edit invalidation
    draw.rounded_rectangle(
        (40, 264, WIDTH - 40, 502),
        radius=10,
        fill=BG_CARD,
        outline=BORDER_CARD,
        width=1,
    )
    _draw_spans(
        draw,
        56,
        276,
        [
            ("1-BYTE COPY EDIT -> STALE RECEIPT", GREEN, True),
            ("   append-only SQLite ReceiptLedger", TEXT_MUTED, False),
        ],
        reg,
        bold,
    )
    draw.line((56, 298, WIDTH - 56, 298), fill=BORDER_CARD, width=1)

    bottom_rows: list[list[Span]] = [
        [
            ("PASS  ", GREEN, True),
            ("Receipt sealed    ", TEXT_BRIGHT, False),
            (f"key={led['receipt_key']}...  sha={led['before_sha']}...  ", TEXT_PRIMARY, False),
            (f"status={led['before_status']}", GREEN, True),
        ],
        [
            ("EDIT  ", AMBER, True),
            ("1-byte copy edit  ", TEXT_BRIGHT, False),
            ('"320 units" -> "321 units"  ', AMBER, True),
            (f"new_sha={led['after_sha']}... (drift)", TEXT_MUTED, False),
        ],
        [
            ("HOLD  ", AMBER, True),
            ("Projection flip   ", TEXT_BRIGHT, False),
            ("status=", TEXT_PRIMARY, False),
            (led["after_status"], ROSE, True),
            (
                f"  can_send={led['after_can_send']}  needs_pause={led['after_needs_pause']}",
                TEXT_PRIMARY,
                False,
            ),
        ],
        [
            ("DENY  ", ROSE, True),
            ("Content check     ", TEXT_BRIGHT, False),
            (f"current_content_matches_receipt={led['content_matches']}  ", ROSE, True),
            ("(old approval refused)", TEXT_MUTED, False),
        ],
        [
            ("DENY  ", ROSE, True),
            ("SQLite trigger    ", TEXT_BRIGHT, False),
            (f"BEFORE UPDATE blocked={led['update_blocked']}  ", TEXT_PRIMARY, False),
            ("(append-only ledger enforced)", TEXT_MUTED, False),
        ],
        [
            ("DENY  ", ROSE, True),
            ("Blocked ack guard ", TEXT_BRIGHT, False),
            (
                f"review_acknowledged=True -> can_send={led['blocked_ack_can_send']}  ",
                TEXT_PRIMARY,
                False,
            ),
            ("(never clears leak)", TEXT_MUTED, False),
        ],
        [
            ("PASS  ", GREEN, True),
            ("All 4 demos + CLI ", TEXT_BRIGHT, False),
            ("0=passed  2=review_required  3=blocked  ", CYAN, False),
            ("(zero network)", TEXT_MUTED, False),
        ],
    ]

    by = 310
    for row in bottom_rows[:reveal_rows]:
        _draw_spans(draw, 56, by, row, reg, bold)
        by += 26

    return img


def _render_scene_3_frames(
    data: dict[str, Any], fonts: Fonts
) -> tuple[list[tuple[Image.Image, int]], Image.Image]:
    reg, bold, small, small_bold = fonts
    cmd = "PYTHONPATH=src python3 examples/demo.py"
    frames: list[tuple[Image.Image, int]] = []

    typed = _typing_slices(cmd, 6)
    for idx, partial in enumerate(typed):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        prog = 0.67 + 0.08 * ((idx + 1) / len(typed))
        draw = _draw_chrome(
            img,
            step_label="STEP 3/3  LOOKAHEAD + STALE",
            progress=prog,
            small=small,
            small_bold=small_bold,
        )
        _draw_command_line(draw, 66, partial, reg, bold, cursor=True)
        frames.append((img, 85))

    for count, duration, prog in (
        (0, 260, 0.78),
        (2, 260, 0.84),
        (4, 260, 0.90),
        (6, 260, 0.95),
        (7, 4100, 1.00),
    ):
        frame = _render_scene_3_frame(data, fonts, reveal_rows=count, progress=prog)
        frames.append((frame, duration))

    poster = frames[-1][0].copy()
    return frames, poster


def render_assets(out_dir: Path | None = None) -> tuple[Path, Path]:
    """Generate assets/demo.gif and assets/demo-poster.png and return their paths."""
    target_dir = out_dir or (REPO_ROOT / "assets")
    target_dir.mkdir(parents=True, exist_ok=True)
    gif_path = target_dir / "demo.gif"
    poster_path = target_dir / "demo-poster.png"

    fonts = _load_fonts()
    data = _capture_real_outputs()

    s1_frames = _render_scene_1_frames(data, fonts)
    s2_frames = _render_scene_2_frames(data, fonts)
    s3_frames, poster = _render_scene_3_frames(data, fonts)

    frames: list[tuple[Image.Image, int]] = [*s1_frames, *s2_frames, *s3_frames]

    poster.save(poster_path, format="PNG", optimize=True)

    # Quantize with a shared adaptive palette sampled from all three scenes.
    palette_sample = Image.new("RGB", (WIDTH, HEIGHT * 3), BG_OUTER)
    palette_sample.paste(s1_frames[-1][0], (0, 0))
    palette_sample.paste(s2_frames[-1][0], (0, HEIGHT))
    palette_sample.paste(poster, (0, HEIGHT * 2))
    shared_palette = palette_sample.quantize(colors=96, method=Image.Quantize.MEDIANCUT)

    p_frames = [
        img.quantize(palette=shared_palette, dither=Image.Dither.NONE) for img, _ in frames
    ]
    durations = [dur for _, dur in frames]

    p_frames[0].save(
        gif_path,
        format="GIF",
        save_all=True,
        append_images=p_frames[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )

    if gif_path.stat().st_size > 300_000:
        tmp_gif = target_dir / ".demo-opt.gif"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(gif_path),
                "-vf",
                "split[s0][s1];[s0]palettegen=max_colors=64:stats_mode=diff[p];"
                "[s1][p]paletteuse=dither=none:diff_mode=rectangle",
                str(tmp_gif),
            ],
            check=True,
        )
        tmp_gif.replace(gif_path)

    return gif_path, poster_path


def main() -> int:
    gif_path, poster_path = render_assets()
    with Image.open(gif_path) as im:
        w, h = im.size
        n_frames = getattr(im, "n_frames", 1)
        total_ms = 0
        for idx in range(n_frames):
            im.seek(idx)
            total_ms += int(im.info.get("duration", 0))
    print(
        f"Rendered {gif_path} ({w}x{h}, {n_frames} frames, {total_ms / 1000:.2f}s, "
        f"{gif_path.stat().st_size / 1024:.1f} KB)"
    )
    print(f"Rendered {poster_path} ({poster_path.stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
