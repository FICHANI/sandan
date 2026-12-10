"""

Owner: stages/s4_field.py. Axioms: A4, A8, A10, A14, A16.

Consumes:
  - defaults/real_fields.txt   (truth-bearing field names)
  - defaults/decoy_fields.txt  (decoy field names + value patterns)
  - net/client.SafeClient.get  (one GET per target; re-fetch, no cache)

Per target (each s2 "finding" path):
  1. state.check_budget(1.0)                    — A7
  2. persist.insert_act(REQUEST, pending)       — A16 WAL open
  3. state.spend(1.0, "field:<path>")           — A7 debit
  4. client.get(host, port, path)               — scope twice, governor, retries
  5. Extract candidate fields from probe.body_text:
       JSON parse → keys (+ scalar values)
       HTML form attrs → name="..." / data-field="..."
       Regex fallback → "key": patterns
       Bounded: MAX_FIELDS per response, MAX_DEPTH for JSON walk.
  6. For each field, classify against real/decoy rules:
       - decoy rules first (safe bias: A8/A10)
       - literal names case-insensitive; regex rules case-sensitive
       - regex rules may match field VALUE too (flag{.*decoy.*})
       - no match → "unknown" (not a claim, not a dismissal)
  7. persist.record_response(...)               — WAL close, act + evidence

Act typing per target (the response act):
  CLAIM   — at least one real field found (the app confesses a truth-bearing name)
  DISMISS — decoys found, no reals (only decoys; A4 rejects them)
  NEGATIVE— fields exist but all unknown (no truth claim either way)
  DISMISS — no fields extracted (nothing to filter)

Per-field CLAIM/DISMISS acts are NOT emitted separately — the card carries the
detail. This keeps the terminal stream readable and is consistent with the
"one card per stage" pattern; the operator drills into a field via
`read <path>#<field>` (a future command) or the drawer.

Why a re-fetch and not a cache:
  s2 stores only body_sha256 + body_bytes (spec §4.2 WAL is content-agnostic).
  s4 needs body_text to parse. A body cache would be an unowned store; the
  honest path is a fresh WAL-wrapped GET. Costs 1.0 per target; budget-bounded.

Aggregate verdict:
  finding      — ≥1 real field across all targets
  stub         — no reals, no decoys (fields exist but all unknown)
  inconclusive — 0 targets, 0 fields, or all targets failed transport

next action:
  real found         → read <path>#<field>   (follow the truth-bearing field)
  decoys only        → verdict              (A4 rejected the candidates)
  fields unknown     → bench <path>         (A3, fallback discrimination)
  nothing fetched    → read <path>          (get structure first)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from sandan.index import cards as cards_mod
from sandan.speak.acts import ActType, emit as emit_act
from sandan.net.client import build_url


STAGE = 4

REAL_FIELDS_PATH = "defaults/real_fields.txt"
DECOY_FIELDS_PATH = "defaults/decoy_fields.txt"

MAX_TARGETS = 100
MAX_FIELDS_PER_RESPONSE = 500
MAX_FIELDS_IN_CARD = 100
MAX_VALUE_PREVIEW = 200
MAX_JSON_DEPTH = 8
MAX_JSON_LIST_ITEMS = 20

# Inline fallbacks. Mirrors the shipped defaults.
_INLINE_REAL: tuple[str, ...] = (
    "waiver", "access_note", "Record", "final", "challenge_secret",
)
_INLINE_DECOY: tuple[str, ...] = (
    "desk_note", "supervisor_note", "advisory", "FLAG",
    r"flag\{.*decoy.*\}",
)

# Heuristic: which entries are regex vs literal. Entries with these
# metacharacters are treated as patterns; anything else is literal.
_REGEX_METACHARS = frozenset("{}*+?[]()|\\^$")
_FORM_NAME_RE = re.compile(
    r'(?:name|data-field|data-name)\s*=\s*["\']([^"\']{1,128})["\']'
)
_JSON_KEY_RE = re.compile(r'"([A-Za-z_][A-Za-z0-9_.-]{0,64})"\s*:')


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FieldRule:
    raw: str
    literal: str | None
    pattern: re.Pattern | None

    @property
    def is_regex(self) -> bool:
        return self.pattern is not None

    def matches(self, text: str) -> bool:
        if not text:
            return False
        if self.pattern is not None:
            return self.pattern.search(text) is not None
        if self.literal is None:
            return False
        return self.literal.lower() == text.lower()


@dataclass
class ExtractedField:
    name: str
    value: str | None
    source: str                     # "json" | "html" | "regex"


@dataclass
class ClassifiedField:
    name: str
    value_preview: str | None
    verdict: str                    # "real" | "decoy" | "unknown"
    matched_rule: str | None
    confidence: str                 # "high" | "medium" | "low"
    source: str


@dataclass
class TargetResult:
    path: str
    url: str
    reachable: bool | None
    status: int | None
    body_bytes: int
    body_available: bool
    fields_extracted: int
    reals: list[ClassifiedField] = field(default_factory=list)
    decoys: list[ClassifiedField] = field(default_factory=list)
    unknown_count: int = 0
    unknowns_preview: list[ClassifiedField] = field(default_factory=list)
    error: str | None = None
    refused_at: str | None = None
    act_type: str = "NEGATIVE"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def run(cfg, persist, state, client, host: str, port: int, *,
        targets=None) -> dict:
    state.set_stage(STAGE)

    real_rules = _load_field_list(REAL_FIELDS_PATH, _INLINE_REAL)
    decoy_rules = _load_field_list(DECOY_FIELDS_PATH, _INLINE_DECOY)

    field_targets = _resolve_targets(persist, targets)
    if not field_targets:
        return _no_targets(persist, host, port, real_rules, decoy_rules)

    results: list[TargetResult] = []
    stopped_reason: str | None = None

    for tgt_path in field_targets[:MAX_TARGETS]:
        if state.stopped:
            stopped_reason = "stopped"
            break
        if state.paused:
            stopped_reason = "paused"
            break
        if not state.check_budget(1.0):
            stopped_reason = "budget"
            break

        url = build_url(host, port, tgt_path, None)
        request_id = persist.insert_act(
            stage=STAGE, act_type="REQUEST", entry=url, status="pending",
            evidence={
                "method": "GET", "path": tgt_path,
                "host": host, "port": port, "action": "field-filter",
            },
        )

        try:
            state.spend(1.0, f"field:{tgt_path}")
        except Exception as e:  # noqa: BLE001 — budget race
            persist.record_response(
                request_id, stage=STAGE, act_type="REFUSE", entry=url,
                status="done", request_status="refused",
                evidence={"claim": "budget-failed",
                          "reason": f"spend-failed:{type(e).__name__}"},
            )
            stopped_reason = "budget"
            break

        probe = client.get(host, port, path=tgt_path)

        if probe.refused_at:
            tr = TargetResult(
                path=tgt_path, url=url, reachable=None,
                status=None, body_bytes=0, body_available=False,
                fields_extracted=0, error=probe.error,
                refused_at=probe.refused_at, act_type="REFUSE",
            )
            persist.record_response(
                request_id, stage=STAGE, act_type="REFUSE", entry=url,
                status="done", request_status="refused",
                evidence=_target_evidence(tr, real_rules, decoy_rules,
                                          refused=True),
            )
            results.append(tr)
            continue

        if probe.reachable is False or probe.body_text is None:
            tr = TargetResult(
                path=tgt_path, url=url, reachable=probe.reachable,
                status=probe.status, body_bytes=probe.body_bytes,
                body_available=False, fields_extracted=0,
                error=probe.error,
            )
            persist.record_response(
                request_id, stage=STAGE, act_type="NEGATIVE", entry=url,
                status="done", request_status="done",
                evidence=_target_evidence(tr, real_rules, decoy_rules),
            )
            results.append(tr)
            continue

        extracted = _extract_fields(probe.body_text)
        classified = [
            _classify_field(f, real_rules, decoy_rules) for f in extracted
        ]
        reals = [c for c in classified if c.verdict == "real"]
        decoys = [c for c in classified if c.verdict == "decoy"]
        unknowns = [c for c in classified if c.verdict == "unknown"]

        act_type = _act_type_for(reals, decoys, unknowns)
        tr = TargetResult(
            path=tgt_path, url=url, reachable=probe.reachable,
            status=probe.status, body_bytes=probe.body_bytes,
            body_available=True, fields_extracted=len(extracted),
            reals=reals, decoys=decoys,
            unknown_count=len(unknowns),
            unknowns_preview=unknowns[:20],
            act_type=act_type,
        )
        persist.record_response(
            request_id, stage=STAGE, act_type=act_type, entry=url,
            status="done", request_status="done",
            evidence=_target_evidence(tr, real_rules, decoy_rules),
        )
        results.append(tr)

    card = _build_card(host, port, results, stopped_reason)
    try:
        cards_mod.validate(card)
    except cards_mod.CardValidationError as e:
        return _blocked(persist, host, port, f"card-invalid:{e}",
                        check="card-validate")

    persist.insert_card(card)

    handoff = _handoff_evidence(results, stopped_reason)
    emit_act(persist, ActType.HANDOFF, entry=f"{host}:{port}",
             stage=STAGE, evidence=handoff)

    return {
        "cards": [card],
        "handoff": {"act_type": "HANDOFF",
                    "entry": f"{host}:{port}",
                    "evidence": handoff},
        "blocked": False,
        "summary": (f"stage 4: {len(results)} targets, "
                    f"verdict={card['verdict']}, "
                    f"reals={_total_reals(results)}"),
        "results": results,
    }


def make_handler(cfg, persist, state, client, *, host=None, port=None,
                 targets=None, target_provider=None):
    def handler() -> dict:
        if target_provider is not None:
            h, p = target_provider()
        elif host is not None and port is not None:
            h, p = host, port
        else:
            parsed = _parse_entry(state.entry)
            if parsed is None:
                return _blocked_no_target(persist, state)
            h, p = parsed
        return run(cfg, persist, state, client, h, p, targets=targets)
    return handler


# ---------------------------------------------------------------------------
# Field list loading
# ---------------------------------------------------------------------------
def _looks_like_regex(raw: str) -> bool:
    return any(ch in _REGEX_METACHARS for ch in raw)


def _load_field_list(path: str | Path, fallback: tuple[str, ...]) -> list[FieldRule]:
    p = Path(path)
    entries: list[str] = []
    if p.exists():
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                entries.append(line)
        except Exception:
            entries = []
    if not entries:
        entries = list(fallback)
    return [_compile_rule(e) for e in entries]


def _compile_rule(raw: str) -> FieldRule:
    if _looks_like_regex(raw):
        try:
            return FieldRule(raw=raw, literal=None,
                             pattern=re.compile(raw))
        except re.error:
            # Broken regex → treat as literal (fallback-first).
            return FieldRule(raw=raw, literal=raw, pattern=None)
    return FieldRule(raw=raw, literal=raw, pattern=None)


# ---------------------------------------------------------------------------
# Field extraction
# ---------------------------------------------------------------------------
def _extract_fields(body: str) -> list[ExtractedField]:
    """Bounded field extraction. JSON first, then HTML attrs, then regex."""
    out: list[ExtractedField] = []
    seen: set[str] = set()

    def add(name: str, value: str | None, source: str) -> None:
        if not name or name in seen or len(out) >= MAX_FIELDS_PER_RESPONSE:
            return
        seen.add(name)
        out.append(ExtractedField(name=name, value=value, source=source))

    # 1. JSON parse (full extraction)
    if body and body.lstrip().startswith(("{", "[")):
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            data = None
        if data is not None:
            _walk_json(data, add, depth=0)

    # 2. HTML form fields and data-field attrs
    for m in _FORM_NAME_RE.finditer(body or ""):
        add(m.group(1), None, "html")

    # 3. JSON-in-text key patterns
    for m in _JSON_KEY_RE.finditer(body or ""):
        add(m.group(1), None, "regex")

    return out


def _walk_json(node, add, *, depth: int) -> None:
    if depth > MAX_JSON_DEPTH:
        return
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, (str, int, float, bool)) or v is None:
                add(str(k), None if v is None else str(v), "json")
            else:
                add(str(k), None, "json")
                _walk_json(v, add, depth=depth + 1)
    elif isinstance(node, list):
        for item in node[:MAX_JSON_LIST_ITEMS]:
            _walk_json(item, add, depth=depth + 1)


# ---------------------------------------------------------------------------
# Classification (A4)
# ---------------------------------------------------------------------------
def _classify_field(field: ExtractedField, real_rules: list[FieldRule],
                    decoy_rules: list[FieldRule]) -> ClassifiedField:
    value = field.value

    # Decoy first (A8/A10 safe bias: if a field could be a decoy, treat as one).
    for rule in decoy_rules:
        if rule.matches(field.name):
            return ClassifiedField(
                name=field.name, value_preview=_preview(value),
                verdict="decoy", matched_rule=rule.raw,
                confidence="high", source=field.source,
            )
    if value:
        for rule in decoy_rules:
            if rule.matches(value):
                return ClassifiedField(
                    name=field.name, value_preview=_preview(value),
                    verdict="decoy", matched_rule=rule.raw,
                    confidence="medium", source=field.source,
                )

    for rule in real_rules:
        if rule.matches(field.name):
            return ClassifiedField(
                name=field.name, value_preview=_preview(value),
                verdict="real", matched_rule=rule.raw,
                confidence="high", source=field.source,
            )
    if value:
        for rule in real_rules:
            if rule.matches(value):
                return ClassifiedField(
                    name=field.name, value_preview=_preview(value),
                    verdict="real", matched_rule=rule.raw,
                    confidence="medium", source=field.source,
                )

    return ClassifiedField(
        name=field.name, value_preview=_preview(value),
        verdict="unknown", matched_rule=None,
        confidence="low", source=field.source,
    )


def _preview(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) <= MAX_VALUE_PREVIEW:
        return value
    return value[:MAX_VALUE_PREVIEW] + "…"


# ---------------------------------------------------------------------------
# Target resolution
# ---------------------------------------------------------------------------
def _resolve_targets(persist, explicit) -> list[str]:
    if explicit is not None:
        return [str(t) for t in explicit if t]
    return _targets_from_db(persist)


def _targets_from_db(persist) -> list[str]:
    """s2 CLAIM acts with verdict=finding are the worth-parsing paths."""
    try:
        rows = persist.conn.execute(
            "SELECT evidence_json FROM acts WHERE stage=2 AND act_type='CLAIM' "
            "ORDER BY id ASC"
        ).fetchall()
    except Exception:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for r in rows:
        try:
            ev = json.loads(r["evidence_json"] or "{}")
        except Exception:
            continue
        if ev.get("verdict") != "finding":
            continue
        path = ev.get("path")
        if path and path not in seen:
            seen.add(path)
            out.append(str(path))
    return out


# ---------------------------------------------------------------------------
# Act typing (per target)
# ---------------------------------------------------------------------------
def _act_type_for(reals, decoys, unknowns) -> str:
    if reals:
        return "CLAIM"
    if decoys:
        return "DISMISS"
    return "NEGATIVE"


def _target_evidence(tr: TargetResult, real_rules, decoy_rules,
                     *, refused: bool = False) -> dict:
    ev: dict = {
        "path": tr.path, "url": tr.url,
        "reachable": tr.reachable, "status": tr.status,
        "body_bytes": tr.body_bytes,
        "body_available": tr.body_available,
        "fields_extracted": tr.fields_extracted,
        "unknown_count": tr.unknown_count,
        "reals_count": len(tr.reals),
        "decoys_count": len(tr.decoys),
        "reals": [_field_row(c) for c in tr.reals[:MAX_FIELDS_IN_CARD]],
        "decoys": [_field_row(c) for c in tr.decoys[:MAX_FIELDS_IN_CARD]],
        "unknowns_preview": [_field_row(c) for c in tr.unknowns_preview],
        "field_lists": {
            "real": [r.raw for r in real_rules],
            "decoy": [r.raw for r in decoy_rules],
        },
    }
    if tr.error:
        ev["error"] = tr.error
    if tr.refused_at:
        ev["refused_at"] = tr.refused_at
    if refused:
        ev["claim"] = "request refused at client boundary"
    elif tr.reals:
        ev["claim"] = (
            f"{len(tr.reals)} real field(s) in {tr.path} "
            f"(first: {tr.reals[0].name})"
        )
    elif tr.decoys:
        ev["claim"] = (
            f"{len(tr.decoys)} decoy field(s) in {tr.path} (A4 rejects them)"
        )
    elif tr.fields_extracted == 0:
        ev["claim"] = f"no fields extracted from {tr.path}"
    else:
        ev["claim"] = (
            f"{tr.unknown_count} unknown field(s) in {tr.path} "
            f"(not in real_fields or decoy_fields)"
        )
    return ev


def _field_row(c: ClassifiedField) -> dict:
    row = {
        "name": c.name, "verdict": c.verdict,
        "matched_rule": c.matched_rule,
        "confidence": c.confidence,
        "source": c.source,
    }
    if c.value_preview is not None:
        row["value_preview"] = c.value_preview
    return row


# ---------------------------------------------------------------------------
# Card
# ---------------------------------------------------------------------------
def _build_card(host, port, results, stopped_reason) -> dict:
    return cards_mod.build(
        stage=STAGE,
        entry=f"{host}:{port}",
        link=_host_link(host, port),
        action="FIELD-FILTER",
        reachable=_agg_reachable(results),
        verdict=_agg_verdict(results),
        evidence={
            "host": host, "port": port,
            "scanned": len(results),
            "stopped_reason": stopped_reason,
            "counts": _counts(results),
            "targets": [_target_row(tr) for tr in results[:MAX_TARGETS]],
        },
        next=_next_action(results, host, port),
    )


def _agg_reachable(results) -> bool | None:
    if not results:
        return None
    if any(tr.reachable is True and tr.body_available for tr in results):
        return True
    if all(tr.reachable is False for tr in results):
        return False
    return None


def _agg_verdict(results) -> str:
    if not results:
        return "inconclusive"
    if any(tr.reals for tr in results):
        return "finding"
    if any(tr.decoys for tr in results):
        return "inconclusive"      # decoys exist but no truth; A4 rejected
    if any(tr.fields_extracted > 0 for tr in results):
        return "stub"
    return "inconclusive"


def _counts(results) -> dict:
    return {
        "targets": len(results),
        "with_reals": sum(1 for tr in results if tr.reals),
        "with_decoys_only": sum(
            1 for tr in results
            if tr.decoys and not tr.reals
        ),
        "all_unknown": sum(
            1 for tr in results
            if tr.fields_extracted > 0 and not tr.reals and not tr.decoys
        ),
        "no_fields": sum(1 for tr in results if tr.fields_extracted == 0),
        "total_reals": _total_reals(results),
        "total_decoys": sum(len(tr.decoys) for tr in results),
    }


def _total_reals(results) -> int:
    return sum(len(tr.reals) for tr in results)


def _target_row(tr: TargetResult) -> dict:
    row = {
        "path": tr.path,
        "act_type": tr.act_type,
        "fields_extracted": tr.fields_extracted,
        "reals": [_field_row(c) for c in tr.reals[:20]],
        "decoys": [_field_row(c) for c in tr.decoys[:20]],
        "unknown_count": tr.unknown_count,
        "unknowns_preview": [_field_row(c) for c in tr.unknowns_preview[:10]],
    }
    if tr.error:
        row["error"] = tr.error
    return row


def _next_action(results, host, port) -> dict:
    if not results:
        return {"action": "enter <next-host:port>",
                "reason": "A13: coverage before conclusion"}

    with_reals = [tr for tr in results if tr.reals]
    if with_reals:
        tr = with_reals[0]
        fld = tr.reals[0]
        return {"action": f"read {tr.path}#{fld.name}",
                "reason": (f"A4: field '{fld.name}' matches "
                           f"real_fields entry '{fld.matched_rule}'")}

    with_decoys = [tr for tr in results if tr.decoys and not tr.reals]
    if with_decoys:
        return {"action": "verdict",
                "reason": "A4: all candidate fields are decoys; form verdict"}

    if any(tr.fields_extracted > 0 for tr in results):
        return {"action": "bench <path>",
                "reason": "A3: no field matched real or decoy lists; "
                          "discriminate gate/stub before verdict"}

    return {"action": "read <path>",
            "reason": "A1: read the artifact to get structure"}


def _handoff_evidence(results, stopped_reason) -> dict:
    return {
        "from": "VERDICT",
        "to": "VERDICT",
        "reason": (f"scanned={len(results)} "
                   f"reals={_total_reals(results)} "
                   f"decoys={sum(len(tr.decoys) for tr in results)} "
                   f"stopped={stopped_reason or 'none'}"),
        "counts": _counts(results),
        "stopped_reason": stopped_reason,
    }


# ---------------------------------------------------------------------------
# Terminal cases
# ---------------------------------------------------------------------------
def _no_targets(persist, host, port, real_rules, decoy_rules) -> dict:
    card = cards_mod.build(
        stage=STAGE,
        entry=f"{host}:{port}",
        link=_host_link(host, port),
        action="FIELD-FILTER",
        reachable=None,
        verdict="inconclusive",
        evidence={
            "host": host, "port": port, "scanned": 0,
            "reason": "no s2 CLAIM(finding) paths to re-fetch",
            "field_lists": {
                "real": [r.raw for r in real_rules],
                "decoy": [r.raw for r in decoy_rules],
            },
        },
        next={"action": "enter <next-host:port>",
              "reason": "A13: nothing to filter; cover more surface"},
    )
    persist.insert_card(card)
    return {
        "cards": [card],
        "handoff": None,
        "blocked": False,
        "summary": "stage 4: no targets from prior sweep",
        "results": [],
    }


def _blocked(persist, host, port, reason, *, check="s4-blocked") -> dict:
    emit_act(persist, ActType.REJECT, entry=f"{host}:{port}", stage=STAGE,
             evidence={"check": check, "reason": reason,
                       "action": "s4_field", "blocked": True})
    blocked_card = {
        "stage": STAGE, "entry": f"{host}:{port}",
        "link": _host_link(host, port), "action": "FIELD-FILTER",
        "reachable": False, "verdict": "inconclusive",
        "evidence": {"check": check, "reason": reason,
                     "blocked": True, "host": host, "port": port},
        "next": {"action": "operator: inspect reject log",
                 "reason": f"A14: {reason}"},
    }
    card_id = None
    try:
        cards_mod.validate(blocked_card)
        card_id = persist.insert_card(blocked_card)
        blocked_card["id"] = card_id
    except Exception:
        pass
    return {
        "cards": [blocked_card] if card_id is not None else [],
        "handoff": None, "blocked": True, "reason": reason,
        "summary": f"stage 4 blocked: {reason}", "results": [],
    }


def _blocked_no_target(persist, state) -> dict:
    emit_act(persist, ActType.REJECT, entry="stage-4", stage=STAGE,
             evidence={"check": "no-target", "reason": "state.entry is unset",
                       "hint": "enter <host:port> before field filter"})
    return {"cards": [], "handoff": None, "blocked": True,
            "reason": "no-target",
            "summary": "stage 4 blocked: no target (enter <host:port> first)",
            "results": []}


def _host_link(host, port):
    if port == 443:
        return f"https://{host}/"
    if port == 80:
        return f"http://{host}/"
    return f"http://{host}:{port}/"


def _parse_entry(entry):
    if not entry:
        return None
    try:
        if "://" in entry:
            from urllib.parse import urlparse
            p = urlparse(entry)
            if not p.hostname:
                return None
            port = p.port or (443 if p.scheme == "https" else 80)
            return p.hostname, port
        if ":" in entry:
            h, ps = entry.rsplit(":", 1)
            if ps.isdigit():
                port = int(ps)
                if 1 <= port <= 65535:
                    return h, port
    except Exception:
        pass
    return None