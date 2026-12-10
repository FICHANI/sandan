"""
Owner: stages/s5_negative.py. Axioms: A5, A11, A13, A14, A16.

Composition:
  1. Baseline: read node_for(host, port). If absent, run baseline.probe
     (WAL-wrapped, one GET).
  2. Topology: graph.topology(persist, host, port).
  3. Prior evidence: every stage 2/3/4 NEGATIVE/DISMISS/CLAIM act matching
     this host:port.
  4. Verdict: aggregate per spec §5.5 tri-state.
  5. Method statement: A5 — the negative's method, formatted, reproducible.
  6. Confidence: high / medium / low, honest per A11.
  7. VERDICT card via insert_card + VERDICT speech act via emit_act.

Card verdict mapping (semantic conclusion):
  finding      — real field found in s4 (A4 truth), OR a CLAIM act with
                 verdict=finding from s2. The app confessed a real surface.
  gated        — s2/s3 gated signals; surface exists but is access-controlled
  stub         — s2/s3 stub signals; surface exists, empty handler
  missing      — baseline unreachable (reachable=False), OR every attempted
                 path conclusively 404/410 (reachable=True, no surface)
  inconclusive — insufficient data to make a claim (A5 honored by refusing
                 to pretend otherwise)

Card reachable (transport truth, INDEPENDENT of verdict per spec §5.5):
  True   — at least one 2xx/3xx response observed
  False  — transport failure (connect refused, DNS fail), OR all probes 404
  None   — timeouts after retries, or no probe at all

"reachable=False with verdict=missing" is a valid, honest combination: the
target is genuinely gone, and we have the method statement to back it.
"reachable=True with verdict=missing" is also valid: the host is up but
nothing we probed exists — a data point, not a failure.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from sandan.index import cards as cards_mod
from sandan.index import graph
from sandan.net import baseline as baseline_mod
from sandan.speak.acts import ActType, emit as emit_act


STAGE = 5
MAX_PRIOR_ROWS = 5000
MAX_LIST_IN_CARD = 20


@dataclass
class PriorEvidence:
    total_requests: int = 0
    s2_negatives: list[dict] = field(default_factory=list)
    s3_negatives: list[dict] = field(default_factory=list)
    s4_reals: list[dict] = field(default_factory=list)
    s4_decoys: list[dict] = field(default_factory=list)
    refusals: list[dict] = field(default_factory=list)

    def counts(self) -> dict:
        return {
            "total_requests": self.total_requests,
            "negatives_s2": len(self.s2_negatives),
            "negatives_s3": len(self.s3_negatives),
            "reals_s4": len(self.s4_reals),
            "decoys_s4": len(self.s4_decoys),
            "refusals": len(self.refusals),
            "gated": sum(
                1 for r in self.s2_negatives + self.s3_negatives
                if r.get("verdict") == "gated"
            ),
            "stub": sum(
                1 for r in self.s2_negatives + self.s3_negatives
                if r.get("verdict") == "stub"
            ),
            "conclusive_missing": sum(
                1 for r in self.s2_negatives + self.s3_negatives
                if r.get("verdict") == "missing"
            ),
            "inconclusive": sum(
                1 for r in self.s2_negatives + self.s3_negatives
                if r.get("verdict") == "inconclusive"
            ),
        }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def run(cfg, persist, state, client, host: str, port: int) -> dict:
    state.set_stage(STAGE)

    # 1. Baseline (re-probe only if we have no node for this target)
    node = graph.node_for(persist, host, port)
    baseline_fresh = False
    if node is None and client is not None:
        baseline_mod.probe(client, persist, state, host, port)
        baseline_fresh = True
        node = graph.node_for(persist, host, port)

    # 2. Topology
    topo = graph.topology(persist, host, port)

    # 3. Prior evidence (stages 2/3/4 acts for this host:port)
    prior = _gather_prior_evidence(persist, host, port)

    # 4. Verdict computation
    verdict, reachable, confidence = _compute_verdict(node, prior, topo)

    # 5. Method statement (A5)
    method = _method_statement(node, prior, cfg, topo)

    # 6. Card
    next_action = _next_action(verdict, reachable, node, prior)
    card = cards_mod.build(
        stage=STAGE,
        entry=f"{host}:{port}",
        link=_host_link(host, port),
        action="VERDICT",
        reachable=reachable,
        verdict=verdict,
        evidence={
            "host": host,
            "port": port,
            "baseline_fresh": baseline_fresh,
            "method": method,
            "confidence": confidence,
            "counts": prior.counts(),
            "reals": prior.s4_reals[:MAX_LIST_IN_CARD],
            "decoys": prior.s4_decoys[:MAX_LIST_IN_CARD],
            "gated_signals": _filter_verdict(
                prior.s2_negatives + prior.s3_negatives, "gated"
            )[:MAX_LIST_IN_CARD],
            "stub_signals": _filter_verdict(
                prior.s2_negatives + prior.s3_negatives, "stub"
            )[:MAX_LIST_IN_CARD],
            "missing_signals": _filter_verdict(
                prior.s2_negatives + prior.s3_negatives, "missing"
            )[:MAX_LIST_IN_CARD],
            "topology": {
                "nodes": topo["nodes_count"],
                "coverage": topo["coverage_count"],
                "coverage_verdicts": topo["coverage_verdicts"],
                "edges": topo["edges_count"],
            },
        },
        next=next_action,
    )

    try:
        cards_mod.validate(card)
    except cards_mod.CardValidationError as e:
        return _blocked(persist, host, port, f"card-invalid:{e}",
                        check="card-validate")

    card_id = persist.insert_card(card)
    card["id"] = card_id

    # 7. VERDICT speech act (A12, A14). Evidence carries the A5 method.
    verdict_evidence = {
        "card_id": card_id,
        "verdict": verdict,
        "next": next_action,
        "reachable": reachable,
        "confidence": confidence,
        "method": method,
        "entry": f"{host}:{port}",
    }
    emit_act(persist, ActType.VERDICT, entry=f"{host}:{port}",
             stage=STAGE, evidence=verdict_evidence)

    return {
        "cards": [card],
        "verdict_act": {
            "act_type": "VERDICT",
            "entry": f"{host}:{port}",
            "evidence": verdict_evidence,
        },
        "blocked": False,
        "summary": (f"stage 5: verdict={verdict} "
                    f"reachable={reachable} confidence={confidence}"),
        "verdict": verdict,
        "reachable": reachable,
        "confidence": confidence,
        "method": method,
    }


def make_handler(cfg, persist, state, client, *, host=None, port=None,
                 target_provider=None):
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
        return run(cfg, persist, state, client, h, p)
    return handler


# ---------------------------------------------------------------------------
# Prior evidence
# ---------------------------------------------------------------------------
'''def _gather_prior_evidence(persist, host: str, port: int) -> PriorEvidence:
    ev = PriorEvidence()
    try:
        rows = persist.conn.execute(
            "SELECT stage, act_type, entry, evidence_json FROM acts "
            "WHERE stage IN (2, 3, 4) "
            "AND act_type IN ('NEGATIVE','DISMISS','CLAIM','REFUSE') "
            "ORDER BY id ASC LIMIT ?",
            (MAX_PRIOR_ROWS,),
        ).fetchall()
    except Exception:
        return ev

    for r in rows:
        try:
            data = json.loads(r["evidence_json"] or "{}")
        except Exception:
            continue
        if data.get("host") != host or data.get("port") != port:
            continue
        entry = {
            "path": data.get("path"),
            "verdict": data.get("verdict") or data.get("new_verdict"),
            "method": data.get("method"),
            "signal": data.get("signal"),
            "status": data.get("status"),
        }
        stage = r["stage"]
        act_type = r["act_type"]
        if act_type == "REFUSE":
            ev.refusals.append(entry)
            ev.total_requests += 1
        elif stage == 2 and act_type == "NEGATIVE":
            ev.s2_negatives.append(entry)
            ev.total_requests += 1
        elif stage == 3 and act_type == "NEGATIVE":
            ev.s3_negatives.append(entry)
            ev.total_requests += 1
        elif stage == 4 and act_type == "CLAIM":
            for f in (data.get("reals") or [])[:MAX_LIST_IN_CARD]:
                ev.s4_reals.append({
                    "path": data.get("path"),
                    "field": f.get("name"),
                    "matched_rule": f.get("matched_rule"),
                })
            ev.total_requests += 1
        elif stage == 4 and act_type == "DISMISS":
            for f in (data.get("decoys") or [])[:MAX_LIST_IN_CARD]:
                ev.s4_decoys.append({
                    "path": data.get("path"),
                    "field": f.get("name"),
                    "matched_rule": f.get("matched_rule"),
                })
            ev.total_requests += 1
    return ev'''

def _gather_prior_evidence(persist, host: str, port: int) -> PriorEvidence:
    ev = PriorEvidence()
    try:
        rows = persist.conn.execute(
            "SELECT stage, act_type, entry, evidence_json FROM acts "
            "WHERE stage IN (2, 3, 4) "
            "AND act_type IN ('NEGATIVE','DISMISS','CLAIM','REFUSE') "
            "ORDER BY id ASC LIMIT ?",
            (MAX_PRIOR_ROWS,),
        ).fetchall()
    except Exception:
        return ev

    for r in rows:
        try:
            data = json.loads(r["evidence_json"] or "{}")
        except Exception:
            continue
        if data.get("host") != host or data.get("port") != port:
            continue
        entry = {
            "path": data.get("path"),
            "verdict": data.get("verdict") or data.get("new_verdict"),
            "method": data.get("method"),
            "signal": data.get("signal"),
            "status": data.get("status"),
        }
        stage = r["stage"]
        act_type = r["act_type"]
        if act_type == "REFUSE":
            ev.refusals.append(entry)
            ev.total_requests += 1
        elif stage == 2 and act_type == "NEGATIVE":
            ev.s2_negatives.append(entry)
            ev.total_requests += 1
        elif stage == 3 and act_type in ("NEGATIVE", "DISMISS"):
            ev.s3_negatives.append(entry)
            ev.total_requests += 1
        elif stage == 4 and act_type == "CLAIM":
            for f in (data.get("reals") or [])[:MAX_LIST_IN_CARD]:
                ev.s4_reals.append({
                    "path": data.get("path"),
                    "field": f.get("name"),
                    "matched_rule": f.get("matched_rule"),
                })
            ev.total_requests += 1
        elif stage == 4 and act_type == "DISMISS":
            for f in (data.get("decoys") or [])[:MAX_LIST_IN_CARD]:
                ev.s4_decoys.append({
                    "path": data.get("path"),
                    "field": f.get("name"),
                    "matched_rule": f.get("matched_rule"),
                })
            ev.total_requests += 1
    return ev

def _filter_verdict(entries: list[dict], verdict: str) -> list[dict]:
    return [e for e in entries if e.get("verdict") == verdict]


# ---------------------------------------------------------------------------
# Verdict + confidence
# ---------------------------------------------------------------------------
def _compute_verdict(node, prior: PriorEvidence, topo: dict
                     ) -> tuple[str, bool | None, str]:
    counts = prior.counts()

    # Any real finding wins — A4 truth
    if counts["reals_s4"] > 0:
        return "finding", True, "high"

    # Conclusive transport failure: reachable=False from baseline
    if node is not None and node.get("reachable") is False:
        return "missing", False, "high"

    # Gated / stub signals from prior stages (surface exists, blocked or empty)
    if counts["gated"] > 0:
        return "gated", True, "medium"
    if counts["stub"] > 0:
        return "stub", True, "medium"

    # Reachable, but everything we tried was 404/410
    if (counts["conclusive_missing"] > 0
            and counts["inconclusive"] == 0
            and counts["refusals"] == 0
            and node is not None
            and node.get("reachable") is True):
        return "missing", True, "medium"

    # Reachable, no sweep yet
    if (node is not None
            and node.get("reachable") is True
            and counts["total_requests"] == 0):
        return "inconclusive", True, "low"

    # Timeouts only (no conclusive transport failure, no responses)
    if (counts["inconclusive"] > 0
            and counts["gated"] == 0
            and counts["stub"] == 0
            and counts["reals_s4"] == 0):
        return "inconclusive", None, "low"

    # Nothing conclusive anywhere
    return "inconclusive", None, "low"


# ---------------------------------------------------------------------------
# Method statement (A5)
# ---------------------------------------------------------------------------
def _method_statement(node, prior: PriorEvidence, cfg: dict,
                      topo: dict) -> str:
    """The negative's method. Reproducible from config + acts table."""
    parts: list[str] = []

    if node is not None:
        r = node.get("reachable")
        if r is True:
            parts.append(f"baseline=reachable(status={node.get('status')})")
        elif r is False:
            parts.append(f"baseline=unreachable({node.get('error') or 'transport'})")
        else:
            parts.append("baseline=inconclusive")
    else:
        parts.append("baseline=not-captured")

    parts.append("config=" + ",".join([
        f"timeout={cfg.get('timeout', 10)}s",
        f"retries={cfg.get('retries', 3)}",
        f"rate={cfg.get('rate', 8)}/s",
        f"per_host_concurrency={cfg.get('per_host_concurrency', 1)}",
    ]))

    c = prior.counts()
    if c["total_requests"]:
        parts.append(f"requests={c['total_requests']}")
        parts.append(
            f"signals=gated:{c['gated']},stub:{c['stub']},"
            f"missing:{c['conclusive_missing']},"
            f"inconclusive:{c['inconclusive']},"
            f"real:{c['reals_s4']},decoy:{c['decoys_s4']}"
        )
    else:
        parts.append("requests=0")

    parts.append(f"coverage={topo.get('coverage_count', 0)}")
    parts.append("wal=spec-4.2")

    return "; ".join(parts)


# ---------------------------------------------------------------------------
# Next action (drives BAIT)
# ---------------------------------------------------------------------------
def _next_action(verdict: str, reachable, node, prior: PriorEvidence) -> dict:
    if verdict == "finding":
        return {"action": "enter <next-host:port>",
                "reason": "A13: cover more surface after a real finding"}
    if verdict == "missing" and reachable is False:
        return {"action": "enter <next-host:port>",
                "reason": "A5: target confirmed unreachable; cover elsewhere"}
    if verdict == "missing" and reachable is True:
        return {"action": "enter <next-host:port>",
                "reason": "A13: host up, no surface; cover elsewhere"}
    if verdict == "gated":
        return {"action": "operator: auth-probe <path>",
                "reason": "A3: gate requires auth or an alternate method"}
    if verdict == "stub":
        return {"action": "read <path>",
                "reason": "A3: stub handler may still leak structure"}
    if reachable is None:
        return {"action": "operator: increase timeout, re-enter",
                "reason": "A5: inconclusive negative has no method yet"}
    return {"action": "operator: increase budget or coverage",
            "reason": "A13: insufficient data for a claim"}


# ---------------------------------------------------------------------------
# Terminal cases
# ---------------------------------------------------------------------------
def _host_link(host, port):
    if port == 443:
        return f"https://{host}/"
    if port == 80:
        return f"http://{host}/"
    return f"http://{host}:{port}/"


def _blocked(persist, host, port, reason, *, check="s5-blocked") -> dict:
    emit_act(persist, ActType.REJECT, entry=f"{host}:{port}", stage=STAGE,
             evidence={"check": check, "reason": reason,
                       "action": "s5_negative", "blocked": True})
    blocked_card = {
        "stage": STAGE, "entry": f"{host}:{port}",
        "link": _host_link(host, port), "action": "VERDICT",
        "reachable": None, "verdict": "inconclusive",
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
        "verdict_act": None, "blocked": True, "reason": reason,
        "summary": f"stage 5 blocked: {reason}",
        "verdict": "inconclusive", "reachable": None, "confidence": "low",
        "method": f"blocked: {reason}",
    }


def _blocked_no_target(persist, state) -> dict:
    emit_act(persist, ActType.REJECT, entry="stage-5", stage=STAGE,
             evidence={"check": "no-target", "reason": "state.entry is unset",
                       "hint": "enter <host:port> before verdict"})
    return {"cards": [], "verdict_act": None, "blocked": True,
            "reason": "no-target",
            "summary": "stage 5 blocked: no target (enter <host:port> first)",
            "verdict": "inconclusive", "reachable": None, "confidence": "low",
            "method": "blocked: no-target"}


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