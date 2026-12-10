"""
Owner: stages/s3_gate.py. Axioms: A3, A5, A14, A16.

Input: s2's NEGATIVE/DISMISS acts (gated / stub / missing / inconclusive).
Passed explicitly OR queried from acts table by stage=2.

Per candidate, ONE OPTIONS probe via net/client.SafeClient.options:
  - WAL open (REQUEST, pending)              — A16
  - state.spend(1.0, "bench:<path>")         — A7
  - client.options(host, port, path)         — scope twice, governor, retries
  - classify OPTIONS result (see _discriminate)
  - WAL close (response act + evidence)      — A16

Discrimination matrix (A3):
  Allow header on OPTIONS       → gated
  OPTIONS 401 / 403             → gated (auth)
  OPTIONS 405                   → gated (path exists, method not advertised)
  OPTIONS 404 / 410             → missing (confirmed absent)
  OPTIONS 200 / 204 no Allow    → stub (empty handler)
  OPTIONS 5xx / timeout / refused → inconclusive

Aggregate verdict: finding > gated > stub > inconclusive > missing (priority
by most-actionable). One card per pass. Empty target set → stub card naming
the reason (A14 still requires a card).

Why s3 matters even after s2:
  s2's GET-only classify labels 401 / 403 / 405 as "missing" (non-2xx path).
  s3's OPTIONS probe distinguishes them: 401/403/405 = gated, 404 = missing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sandan.index import cards as cards_mod
from sandan.speak.acts import ActType, emit as emit_act
from sandan.net.client import build_url


STAGE = 3
MAX_TARGETS_TO_BENCH = 500
MAX_TARGETS_IN_CARD = 100

_TARGET_VERDICTS = frozenset({"gated", "stub", "missing", "inconclusive"})

_VERDICT_TO_ACT = {
    "finding": "CLAIM",
    "gated": "NEGATIVE",
    "stub": "NEGATIVE",
    "missing": "DISMISS",
    "inconclusive": "NEGATIVE",
}

_AGG_PRIORITY = ("finding", "gated", "stub", "inconclusive", "missing")


@dataclass(frozen=True)
class BenchTarget:
    path: str
    prior_verdict: str
    prior_evidence: dict


@dataclass
class BenchResult:
    path: str
    prior_verdict: str
    new_verdict: str
    status: int | None
    allow: str | None
    method_statement: str
    reachable: bool | None
    error: str | None
    refused_at: str | None
    attempts: int
    timing_ms: int


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def run(cfg, persist, state, client, host: str, port: int, *,
        targets=None) -> dict:
    """Run stage 3. Returns {cards, handoff, blocked, summary, results}."""
    state.set_stage(STAGE)

    bench_targets = _resolve_targets(persist, targets)
    if not bench_targets:
        return _no_targets(persist, host, port)

    results: list[BenchResult] = []
    stopped_reason: str | None = None

    for tgt in bench_targets[:MAX_TARGETS_TO_BENCH]:
        if state.stopped:
            stopped_reason = "stopped"
            break
        if state.paused:
            stopped_reason = "paused"
            break
        if not state.check_budget(1.0):
            stopped_reason = "budget"
            break

        url = build_url(host, port, tgt.path, None)

        # WAL open
        request_id = persist.insert_act(
            stage=STAGE, act_type="REQUEST", entry=url, status="pending",
            evidence={
                "method": "OPTIONS", "path": tgt.path,
                "host": host, "port": port,
                "action": "gate-bench",
                "prior_verdict": tgt.prior_verdict,
            },
        )

        # A7 debit
        try:
            state.spend(1.0, f"bench:{tgt.path}")
        except Exception as e:  # noqa: BLE001 — budget race
            persist.record_response(
                request_id, stage=STAGE, act_type="REFUSE", entry=url,
                status="done", request_status="refused",
                evidence={"claim": "budget-failed",
                          "reason": f"spend-failed:{type(e).__name__}"},
            )
            stopped_reason = "budget"
            break

        probe = client.options(host, port, path=tgt.path)
        new_verdict, method_stmt = _discriminate(probe)
        act_type = _VERDICT_TO_ACT[new_verdict]

        evidence = {
            "claim": (f"{new_verdict}: OPTIONS {tgt.path} -> "
                      f"{probe.status if probe.status is not None else 'no-status'}"
                      f" ({method_stmt})"),
            "method": "OPTIONS",
            "path": tgt.path,
            "url": url,
            "prior_verdict": tgt.prior_verdict,
            "new_verdict": new_verdict,
            "method_statement": method_stmt,
            "status": probe.status,
            "allow": probe.headers.get("allow"),
            "reachable": probe.reachable,
            "attempts": probe.attempts,
            "timing_ms": probe.timing_ms,
            "error": probe.error,
            "refused_at": probe.refused_at,
        }
        if act_type == "DISMISS":
            evidence["field"] = "path"
            evidence["source"] = "gate-bench"

        persist.record_response(
            request_id, stage=STAGE, act_type=act_type, entry=url,
            status="done",
            request_status=("refused" if probe.refused_at else "done"),
            evidence=evidence,
        )

        results.append(BenchResult(
            path=tgt.path, prior_verdict=tgt.prior_verdict,
            new_verdict=new_verdict, status=probe.status,
            allow=probe.headers.get("allow"),
            method_statement=method_stmt,
            reachable=probe.reachable, error=probe.error,
            refused_at=probe.refused_at, attempts=probe.attempts,
            timing_ms=probe.timing_ms,
        ))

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
        "summary": (f"stage 3: benched {len(results)}, "
                    f"verdict={card['verdict']}"),
        "results": results,
    }


def make_handler(cfg, persist, state, client, *, host=None, port=None,
                 targets=None, target_provider=None):
    """Return a no-arg handler for orchestration (s5, or a direct command)."""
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
# Discrimination (A3)
# ---------------------------------------------------------------------------
def _discriminate(probe) -> tuple[str, str]:
    """Return (verdict, method_statement). A5: statement is the method."""
    if probe.refused_at:
        return "inconclusive", f"OPTIONS refused at {probe.refused_at} (scope)"
    if probe.reachable is False:
        return "inconclusive", (
            f"OPTIONS transport failure ({probe.error or 'unknown'})"
        )
    if probe.reachable is None:
        return "inconclusive", (
            f"OPTIONS timeout after {probe.attempts} attempt(s)"
        )

    allow = probe.headers.get("allow")
    status = probe.status

    if allow:
        return "gated", f"OPTIONS advertises Allow: {allow}"
    if status in (401, 403):
        return "gated", f"OPTIONS {status} (auth required)"
    if status == 405:
        return "gated", "OPTIONS 405 (path exists; method not advertised)"
    if status in (404, 410):
        return "missing", f"OPTIONS {status} (no handler)"
    if status in (200, 204):
        return "stub", f"OPTIONS {status} with no Allow header"
    if status is not None and 200 <= status < 300:
        return "stub", f"OPTIONS {status} with no Allow header"
    if status is not None and 500 <= status < 600:
        return "inconclusive", f"OPTIONS {status} (server error)"
    return "inconclusive", f"OPTIONS status {status}"


# ---------------------------------------------------------------------------
# Target resolution
# ---------------------------------------------------------------------------
def _resolve_targets(persist, explicit) -> list[BenchTarget]:
    if explicit is not None:
        return _normalize_targets(explicit)
    return _targets_from_db(persist)


def _normalize_targets(items) -> list[BenchTarget]:
    out: list[BenchTarget] = []
    for t in items or []:
        if isinstance(t, BenchTarget):
            out.append(t)
        elif isinstance(t, str):
            out.append(BenchTarget(path=t, prior_verdict="unknown",
                                   prior_evidence={}))
        elif isinstance(t, dict):
            path = t.get("path")
            if path:
                out.append(BenchTarget(
                    path=str(path),
                    prior_verdict=str(t.get("verdict", "unknown")),
                    prior_evidence=t,
                ))
    return out


def _targets_from_db(persist) -> list[BenchTarget]:
    try:
        rows = persist.conn.execute(
            "SELECT evidence_json FROM acts WHERE stage=2 "
            "AND act_type IN ('NEGATIVE','DISMISS') ORDER BY id ASC"
        ).fetchall()
    except Exception:
        return []
    out: list[BenchTarget] = []
    seen: set[str] = set()
    for r in rows:
        try:
            ev = json.loads(r["evidence_json"] or "{}")
        except Exception:
            continue
        verdict = ev.get("verdict")
        path = ev.get("path")
        if verdict not in _TARGET_VERDICTS or not path:
            continue
        if path in seen:
            continue
        seen.add(path)
        out.append(BenchTarget(path=path, prior_verdict=str(verdict),
                               prior_evidence=ev))
    return out


# ---------------------------------------------------------------------------
# Card
# ---------------------------------------------------------------------------
def _build_card(host, port, results, stopped_reason) -> dict:
    return cards_mod.build(
        stage=STAGE,
        entry=f"{host}:{port}",
        link=_host_link(host, port),
        action="BENCH",
        reachable=_agg_reachable(results),
        verdict=_agg_verdict(results),
        evidence={
            "host": host, "port": port,
            "benched": len(results),
            "stopped_reason": stopped_reason,
            "counts": _counts(results),
            "targets": [_row(r) for r in results[:MAX_TARGETS_IN_CARD]],
            "targets_truncated": len(results) > MAX_TARGETS_IN_CARD,
        },
        next=_next_action(results, host, port),
    )


def _agg_reachable(results) -> bool | None:
    if not results:
        return None
    if any(r.new_verdict in ("gated", "stub", "finding") for r in results):
        return True
    if all(r.new_verdict == "missing" for r in results):
        return False
    return None


def _agg_verdict(results) -> str:
    if not results:
        return "stub"
    for v in _AGG_PRIORITY:
        if any(r.new_verdict == v for r in results):
            return v
    return "inconclusive"


def _counts(results) -> dict:
    c = {"gated": 0, "stub": 0, "missing": 0,
         "inconclusive": 0, "finding": 0}
    for r in results:
        if r.new_verdict in c:
            c[r.new_verdict] += 1
    return c


def _row(r: BenchResult) -> dict:
    row = {
        "path": r.path, "prior_verdict": r.prior_verdict,
        "new_verdict": r.new_verdict,
        "method_statement": r.method_statement,
        "status": r.status, "allow": r.allow,
        "reachable": r.reachable, "attempts": r.attempts,
        "timing_ms": r.timing_ms,
    }
    if r.error:
        row["error"] = r.error
    return row


def _next_action(results, host, port) -> dict:
    if not results:
        return {"action": "verdict",
                "reason": "A3: nothing to bench; advance to verdict"}

    with_allow = [r for r in results if r.allow and r.new_verdict == "gated"]
    if with_allow:
        best = with_allow[0]
        method = _first_method(best.allow, exclude={"OPTIONS"})
        return {"action": (f"{method} {best.path}" if method
                           else f"probe {best.path}"),
                "reason": f"A3: gated; Allow: {best.allow}"}

    gated = [r for r in results if r.new_verdict == "gated"]
    if gated:
        return {"action": f"auth-probe {gated[0].path}",
                "reason": "A3: gated; no Allow header; try auth or alt method"}

    stubs = [r for r in results if r.new_verdict == "stub"]
    if stubs:
        return {"action": f"read {stubs[0].path}",
                "reason": "A3: stub handler; read for structure"}

    if any(r.new_verdict == "inconclusive" for r in results):
        return {"action": "operator: increase timeout or retry",
                "reason": "A5: inconclusive result is not a claim"}

    return {"action": "verdict",
            "reason": "A3: failures confirmed missing; form verdict"}


def _first_method(allow: str, *, exclude: set[str]) -> str | None:
    for part in (allow or "").split(","):
        m = part.strip().upper()
        if m and m not in exclude:
            return m
    return None


def _handoff_evidence(results, stopped_reason) -> dict:
    return {
        "from": "CONFESS",
        "to": "VERDICT",
        "reason": (f"benched={len(results)} "
                   f"gated={sum(1 for r in results if r.new_verdict == 'gated')} "
                   f"stub={sum(1 for r in results if r.new_verdict == 'stub')} "
                   f"missing={sum(1 for r in results if r.new_verdict == 'missing')} "
                   f"inconclusive={sum(1 for r in results if r.new_verdict == 'inconclusive')} "
                   f"stopped={stopped_reason or 'none'}"),
        "counts": _counts(results),
        "stopped_reason": stopped_reason,
    }


def _host_link(host, port):
    if port == 443:
        return f"https://{host}/"
    if port == 80:
        return f"http://{host}/"
    return f"http://{host}:{port}/"


# ---------------------------------------------------------------------------
# Terminal cases
# ---------------------------------------------------------------------------
def _no_targets(persist, host, port) -> dict:
    card = cards_mod.build(
        stage=STAGE,
        entry=f"{host}:{port}",
        link=_host_link(host, port),
        action="BENCH",
        reachable=None,
        verdict="stub",
        evidence={"host": host, "port": port, "benched": 0,
                  "reason": "no gated/stub/missing candidates from prior sweep"},
        next={"action": "verdict",
              "reason": "A3: nothing to bench; advance to verdict"},
    )
    persist.insert_card(card)
    return {
        "cards": [card],
        "handoff": None,
        "blocked": False,
        "summary": "stage 3: no targets; nothing to bench",
        "results": [],
    }


def _blocked(persist, host, port, reason, *, check="s3-blocked") -> dict:
    emit_act(persist, ActType.REJECT, entry=f"{host}:{port}", stage=STAGE,
             evidence={"check": check, "reason": reason,
                       "action": "s3_gate", "blocked": True})
    blocked_card = {
        "stage": STAGE, "entry": f"{host}:{port}",
        "link": _host_link(host, port), "action": "BENCH",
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
        "summary": f"stage 3 blocked: {reason}", "results": [],
    }


def _blocked_no_target(persist, state) -> dict:
    emit_act(persist, ActType.REJECT, entry="stage-3", stage=STAGE,
             evidence={"check": "no-target", "reason": "state.entry is unset",
                       "hint": "enter <host:port> before bench"})
    return {"cards": [], "handoff": None, "blocked": True,
            "reason": "no-target",
            "summary": "stage 3 blocked: no target (enter <host:port> first)",
            "results": []}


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