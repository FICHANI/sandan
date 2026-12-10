"""sandan/stages/s2_confess.py — Stage 2: oracle sweep, openapi-first.

Owner: stages/s2_confess.py. Axioms: A1, A2, A3, A5, A13, A14, A16.

Flow:
  1. state.set_stage(2)
  2. Prioritize wordlist: openapi-family paths first ("oracle sequence,
     openapi-first"). Idempotent if already ordered.
  3. oracles.sweep(...) — per-request WAL already done in net/oracles.py.
  4. Aggregate SweepResult into ONE card (spec §5.5 aggregate pattern).
  5. persist.insert_card(card) — aggregate, not tied to any single response.
  6. Emit one HANDOFF summarizing the sweep (CONFESS -> VERDICT) and return
     it in the result so the terminal can render without a second write.

Why insert_card, not record_response(cards=[...]):
  Spec §4.2's "cards in same transaction" rule ties cards to ONE response.
  This card aggregates N requests. insert_card is the correct entry point
  (same pattern as s1_read's blocked path). The per-path WAL trail lives in
  the REQUEST/CLAIM/NEGATIVE/DISMISS rows oracles already wrote.

Card verdict (aggregate):
  finding      - >=1 finding; next points at best openapi-family finding
  gated        - no finding but >=1 gated; next benches a gated path (A3)
  stub         - only stubs; next reads the stub
  missing      - all attempts concluded "missing"
  inconclusive - attempted==0, or mixed inconclusive/refused
"""

from __future__ import annotations

import re

from sandan.index import cards as cards_mod
from sandan.net import oracles
from sandan.speak.acts import ActType, emit as emit_act


STAGE = 2
MAX_PATHS_IN_CARD = 100

_OPENAPI_RE = re.compile(
    r"(openapi|swagger|redoc|api[-_]docs|apidocs|openid-configuration)",
    re.IGNORECASE,
)

_VERDICT_PRIORITY = {
    "finding": 0, "gated": 1, "stub": 2, "inconclusive": 3, "missing": 4,
}


def run(cfg, persist, state, client, host, port, *,
        paths=None, cost_per_attempt: float = 1.0) -> dict:
    """Run stage 2. Returns {cards, handoff, blocked, summary, sweep}."""
    state.set_stage(STAGE)

    candidates = paths if paths is not None else oracles.load_wordlist()
    ordered = _prioritize_openapi(candidates)

    swp = oracles.sweep(
        client, persist, state, host, port,
        paths=ordered, cost_per_attempt=cost_per_attempt,
    )

    card = _build_card(swp, host, port)
    try:
        cards_mod.validate(card)
    except cards_mod.CardValidationError as e:
        return _blocked(persist, state, host, port,
                        f"card-invalid:{e}", check="card-validate")

    card_id = persist.insert_card(card)
    card["id"] = card_id

    handoff_evidence = _handoff_evidence(swp)
    emit_act(
        persist, ActType.HANDOFF,
        entry=f"{host}:{port}",
        stage=STAGE,
        evidence=handoff_evidence,
    )

    return {
        "cards": [card],
        "handoff": {
            "act_type": "HANDOFF",
            "entry": f"{host}:{port}",
            "evidence": handoff_evidence,
        },
        "blocked": False,
        "summary": (
            f"stage 2: {swp.attempted} paths, verdict={card['verdict']}, "
            f"findings={swp.findings}"
        ),
        "sweep": swp,
    }


def make_handler(cfg, persist, state, client, *, host=None, port=None,
                 paths=None, target_provider=None):
    """Return a no-arg handler for Loop.register("CONFESS", ...)."""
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
        return run(cfg, persist, state, client, h, p, paths=paths)
    return handler


# ---------------------------------------------------------------------------
# internals
# ---------------------------------------------------------------------------
def _prioritize_openapi(paths: list[str]) -> list[str]:
    family, rest = [], []
    for p in paths:
        (family if _OPENAPI_RE.search(p) else rest).append(p)
    return family + rest


def _build_card(swp, host: str, port: int) -> dict:
    return cards_mod.build(
        stage=STAGE,
        entry=f"{host}:{port}",
        link=_host_link(host, port),
        action="ORACLE-SWEEP",
        reachable=_reachable(swp),
        verdict=_aggregate_verdict(swp),
        evidence={
            "host": host, "port": port,
            "attempted": swp.attempted,
            "stopped_reason": swp.stopped_reason,
            "counts": _counts(swp),
            "paths_checked": [
                _path_row(h)
                for h in sorted(swp.hits, key=_hit_priority)[:MAX_PATHS_IN_CARD]
            ],
            "paths_truncated": len(swp.hits) > MAX_PATHS_IN_CARD,
        },
        next=_next_action(swp, host, port),
    )


def _aggregate_verdict(swp) -> str:
    if swp.attempted == 0:
        return "inconclusive"
    if swp.findings > 0:
        return "finding"
    if swp.gated > 0:
        return "gated"
    if swp.stub > 0:
        return "stub"
    if swp.inconclusive > 0 or swp.refused > 0:
        return "inconclusive"
    return "missing"


def _reachable(swp):
    if swp.attempted == 0:
        return None
    if swp.findings + swp.gated + swp.stub > 0:
        return True
    if swp.inconclusive > 0:
        return None
    if swp.refused > 0:
        return None
    return False


def _next_action(swp, host: str, port: int) -> dict:
    if swp.attempted == 0:
        return {"action": "operator: set scope / increase budget",
                "reason": "A14: no attempt made, no conclusion possible"}
    if swp.findings > 0:
        best = _best_hit(swp.hits, {"finding"})
        if best is not None:
            return {"action": f"GET {best.path}",
                    "reason": "A2: application confessed its surface"}
    if swp.gated > 0:
        best = _best_hit(swp.hits, {"gated"})
        if best is not None:
            return {"action": f"bench {best.path} (GET, OPTIONS)",
                    "reason": "A3: gated response demands method probe"}
    if swp.stub > 0:
        best = _best_hit(swp.hits, {"stub"})
        if best is not None:
            return {"action": f"read {best.path}",
                    "reason": "A3: stub response may still leak structure"}
    if swp.inconclusive > 0:
        return {"action": "operator: increase timeout or budget",
                "reason": "A5: inconclusive result is not a claim"}
    return {"action": "enter <next-host:port>",
            "reason": "A13: coverage before conclusion"}


def _best_hit(hits, verdicts: set):
    for h in hits:
        if h.verdict in verdicts and _OPENAPI_RE.search(h.path):
            return h
    for h in hits:
        if h.verdict in verdicts:
            return h
    return None


def _hit_priority(h) -> tuple:
    return (_VERDICT_PRIORITY.get(h.verdict, 99),
            0 if _OPENAPI_RE.search(h.path) else 1,
            h.path)


def _path_row(h) -> dict:
    return {
        "path": h.path,
        "method": h.method,
        "result": str(h.status) if h.status is not None else None,
        "verdict": h.verdict,
        "signal": h.signal,
        "reachable": h.reachable,
        "body_sha256": h.body_sha256,
        "timing_ms": h.timing_ms,
        "attempts": h.attempts,
        "error": h.error,
    }


def _counts(swp) -> dict:
    return {
        "findings": swp.findings, "gated": swp.gated, "stub": swp.stub,
        "missing": swp.missing, "inconclusive": swp.inconclusive,
        "refused": swp.refused,
    }


def _handoff_evidence(swp) -> dict:
    return {
        "from": "CONFESS",
        "to": "VERDICT",
        "reason": (
            f"attempted={swp.attempted} "
            f"findings={swp.findings} gated={swp.gated} stub={swp.stub} "
            f"missing={swp.missing} inconclusive={swp.inconclusive} "
            f"refused={swp.refused} stopped={swp.stopped_reason or 'none'}"
        ),
        "counts": _counts(swp),
        "stopped_reason": swp.stopped_reason,
    }


def _host_link(host: str, port: int) -> str:
    if port == 443:
        return f"https://{host}/"
    if port == 80:
        return f"http://{host}/"
    return f"http://{host}:{port}/"


def _parse_entry(entry: str | None):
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
            h, port_s = entry.rsplit(":", 1)
            if port_s.isdigit():
                port = int(port_s)
                if 1 <= port <= 65535:
                    return h, port
    except Exception:
        pass
    return None


def _blocked(persist, state, host: str, port: int, reason: str,
             *, check: str = "s2-blocked") -> dict:
    emit_act(
        persist, ActType.REJECT,
        entry=f"{host}:{port}",
        stage=STAGE,
        evidence={"check": check, "reason": reason,
                  "action": "s2_confess", "blocked": True},
    )
    blocked_card = {
        "stage": STAGE,
        "entry": f"{host}:{port}",
        "link": _host_link(host, port),
        "action": "ORACLE-SWEEP",
        "reachable": False,
        "verdict": "inconclusive",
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
        "handoff": None,
        "blocked": True,
        "reason": reason,
        "summary": f"stage 2 blocked: {reason}",
        "sweep": None,
    }


def _blocked_no_target(persist, state) -> dict:
    emit_act(
        persist, ActType.REJECT,
        entry="stage-2",
        stage=STAGE,
        evidence={"check": "no-target", "reason": "state.entry is unset",
                  "hint": "enter <host:port> before CONFESS"},
    )
    return {
        "cards": [],
        "handoff": None,
        "blocked": True,
        "reason": "no-target",
        "summary": "stage 2 blocked: no target (enter <host:port> first)",
        "sweep": None,
    }