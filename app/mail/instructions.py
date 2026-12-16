"""Deterministic parser: free-text email -> proposed policy operations. Never executes anything.

Unrecognised or relative wording ("a bit more aggressive", "halve it") is reported as AMBIGUOUS and triggers a
clarification reply; we never guess a number. Hard limits are enforced later by policy validation, not here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from ..policy import AMENDABLE_FIELDS, Policy

NUM = r"(\d+(?:\.\d+)?)"
PCT_FIELDS = {"max_position_pct", "target_position_pct", "cash_reserve_pct", "max_total_exposure_pct", "sector_cap_pct",
              "daily_loss_halt_pct", "drawdown_halt_pct", "stop_loss_pct", "take_profit_pct"}
INT_FIELDS = {"max_open_positions", "max_holding_sessions", "entry_cutoff_minutes_before_close"}
DEC_FIELDS = {"min_score", "min_source_multiplier"}
LIST_FIELDS = {"blocked_tickers", "excluded_sectors", "allowed_sources"}
DATE_FIELDS = {"pilot_start", "pilot_end"}

PHRASES: list[tuple[str, str]] = [
    (rf"(?:max(?:imum)?|cap)\s+(?:single[- ]stock\s+|per[- ]stock\s+|position\s+|stock\s+)+(?:size\s+|cap\s+|limit\s+|weight\s+)?(?:to|at|of|=|:)?\s*{NUM}\s*%?", "max_position_pct"),
    (rf"target\s+position\s+(?:size\s+)?(?:to|at|of|=|:)?\s*{NUM}\s*%?", "target_position_pct"),
    (rf"cash\s+(?:reserve|buffer)\s+(?:to|at|of|=|:)?\s*{NUM}\s*%?", "cash_reserve_pct"),
    (rf"stop[- ]?loss\s+(?:to|at|of|=|:)?\s*{NUM}\s*%?", "stop_loss_pct"),
    (rf"take[- ]?profit\s+(?:to|at|of|=|:)?\s*{NUM}\s*%?", "take_profit_pct"),
    (rf"max(?:imum)?\s+total\s+exposure\s+(?:to|at|of|=|:)?\s*{NUM}\s*%?", "max_total_exposure_pct"),
    (rf"sector\s+cap\s+(?:to|at|of|=|:)?\s*{NUM}\s*%?", "sector_cap_pct"),
    (rf"daily\s+loss\s+(?:halt|limit)\s+(?:to|at|of|=|:)?\s*{NUM}\s*%?", "daily_loss_halt_pct"),
    (rf"drawdown\s+(?:halt|limit)\s+(?:to|at|of|=|:)?\s*{NUM}\s*%?", "drawdown_halt_pct"),
    (rf"max(?:imum)?\s+open\s+positions\s+(?:to|at|of|=|:)?\s*{NUM}", "max_open_positions"),
    (rf"max(?:imum)?\s+hold(?:ing)?(?:\s+period)?\s+(?:to|at|of|=|:)?\s*{NUM}\s*(?:trading\s+)?(?:sessions?|days?)?", "max_holding_sessions"),
    (rf"min(?:imum)?\s+score\s+(?:to|at|of|=|:)?\s*{NUM}", "min_score"),
    (rf"min(?:imum)?\s+source\s+(?:reliability|multiplier)\s+(?:to|at|of|=|:)?\s*{NUM}", "min_source_multiplier"),
    (rf"entry\s+cut-?off\s+(?:to|at|of|=|:)?\s*{NUM}\s*(?:min|minutes)?", "entry_cutoff_minutes_before_close"),
]
RELATIVE = re.compile(r"\b(half|double|triple|a (?:bit|little)|slightly|somewhat|more aggressive|less aggressive|more conservative|"
                      r"increase|decrease|reduce|raise|lower|loosen|tighten|bigger|smaller|ASAP)\b", re.I)
BLOCK = re.compile(r"\b(?:block|blacklist|exclude|avoid|do not trade|don't trade|stop trading)\s+(?:ticker|tickers|stock|stocks|symbol|symbols)?\s*:?\s*([A-Z]{1,5}(?:\s*(?:,|and|&)\s*[A-Z]{1,5})*)\b")
UNBLOCK = re.compile(r"\b(?:unblock|un-block|allow|resume trading)\s+(?:ticker|tickers|stock|stocks|symbol|symbols)?\s*:?\s*([A-Z]{1,5}(?:\s*(?:,|and|&)\s*[A-Z]{1,5})*)\b")
SECTOR = re.compile(r"\bexclude\s+(?:the\s+)?sector\s*:?\s*([a-z][a-z &-]{2,30})", re.I)
DATE_RE = re.compile(r"pilot[_ ](start|end)\s*(?:to|at|=|:)?\s*(\d{4}-\d{2}-\d{2})", re.I)
KEYVAL = re.compile(r"^\s*([a-z_]+)\s*[:=]\s*(.+?)\s*$", re.I)
STOP_WORDS = {"A", "AN", "THE", "AND", "OR", "TO", "OF", "FOR", "NOT", "ALL", "ANY", "IT", "IS", "AT", "ON", "IN", "STOCK", "STOCKS", "TRADING", "TICKER"}


@dataclass
class Op:
    field: str
    op: str       # set | add | remove
    value: Any
    line: str


@dataclass
class Parsed:
    ops: list[Op] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    unrecognised: list[str] = field(default_factory=list)


def clean_body(text: str) -> str:
    """Drop quoted replies, signatures and URLs so quoted history cannot be re-read as instructions."""
    lines = []
    for ln in text.replace("\r", "").split("\n"):
        s = ln.strip()
        if s.startswith(">"):
            continue
        if re.match(r"^(On .+wrote:|-{2,}\s*Original Message|From:\s.+@)", s, re.I):
            break
        if s == "--" or s.lower().startswith("sent from my"):
            break
        lines.append(ln)
    return "\n".join(lines)


def _dec(v: str) -> Decimal | None:
    try:
        return Decimal(v)
    except InvalidOperation:
        return None


def _tickers(s: str) -> list[str]:
    return [t for t in re.findall(r"[A-Z]{1,5}", s) if t not in STOP_WORDS]


def parse_instruction(subject: str, body: str) -> Parsed:
    p = Parsed()
    text = clean_body(body)
    for i, raw in enumerate([subject] + text.split("\n")):
        ln = raw.strip()
        if not ln:
            continue
        is_subject = i == 0
        matched = False
        kv = KEYVAL.match(ln)
        if kv and kv.group(1).lower() in AMENDABLE_FIELDS:
            f, v = kv.group(1).lower(), kv.group(2).strip().rstrip("%").strip()
            if f in PCT_FIELDS | DEC_FIELDS:
                d = _dec(v)
                if d is not None:
                    p.ops.append(Op(f, "set", d, ln)); matched = True
            elif f in INT_FIELDS:
                if re.fullmatch(r"\d+", v):
                    p.ops.append(Op(f, "set", int(v), ln)); matched = True
            elif f in DATE_FIELDS:
                try:
                    p.ops.append(Op(f, "set", date.fromisoformat(v), ln)); matched = True
                except ValueError:
                    pass
            elif f in LIST_FIELDS:
                items = [x.strip() for x in re.split(r"[,;]", v) if x.strip()]
                p.ops.append(Op(f, "set", [] if v.lower() in ("none", "[]", "null") else items, ln)); matched = True
            if matched:
                continue
        low = ln
        for pat, f in PHRASES:
            m = re.search(pat, low, re.I)
            if m:
                d = _dec(m.group(1))
                if d is not None:
                    p.ops.append(Op(f, "set", int(d) if f in INT_FIELDS and d == d.to_integral() else d, ln)); matched = True
                break
        m = BLOCK.search(ln)
        if m and not matched:
            ts = _tickers(m.group(1))
            if ts:
                p.ops.append(Op("blocked_tickers", "add", ts, ln)); matched = True
        m = UNBLOCK.search(ln)
        if m and not matched:
            ts = _tickers(m.group(1))
            if ts:
                p.ops.append(Op("blocked_tickers", "remove", ts, ln)); matched = True
        m = SECTOR.search(ln)
        if m and not matched:
            p.ops.append(Op("excluded_sectors", "add", [m.group(1).strip().lower()], ln)); matched = True
        m = DATE_RE.search(ln)
        if m and not matched:
            try:
                p.ops.append(Op(f"pilot_{m.group(1).lower()}", "set", date.fromisoformat(m.group(2)), ln)); matched = True
            except ValueError:
                pass
        if is_subject:
            continue   # the subject may carry an instruction, but is never reported as ambiguous/unrecognised noise
        if not matched and RELATIVE.search(ln) and re.search(r"position|stop|profit|risk|reserve|exposure|hold|score|trade|aggress|conserv|size|cash", ln, re.I):
            p.ambiguous.append(ln)
        elif not matched and re.search(r"\d", ln) and re.search(r"position|stop|profit|reserve|exposure|hold|score|limit|halt|cap\b|cash|risk|ticker|sector", ln, re.I):
            p.unrecognised.append(ln)
    return p


def resolve(parsed: Parsed, current: Policy) -> tuple[dict[str, Any], list[str]]:
    """Turn ops into a concrete changes dict relative to the current policy. Conflicting duplicate sets are ambiguous."""
    changes: dict[str, Any] = {}
    conflicts: list[str] = []
    cur = current.model_dump()
    for op in parsed.ops:
        if op.op == "set":
            if op.field in changes and changes[op.field] != op.value:
                conflicts.append(f"conflicting values for {op.field}: {changes[op.field]} vs {op.value}")
            changes[op.field] = op.value
        else:
            base = list(changes.get(op.field, cur.get(op.field) or []))
            if op.op == "add":
                base += [v.upper() if op.field == "blocked_tickers" else v for v in op.value]
            else:
                base = [x for x in base if x not in op.value]
            changes[op.field] = sorted(set(base))
    return changes, conflicts
