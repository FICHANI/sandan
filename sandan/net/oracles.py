"""
Owner: net/oracles.py. Axioms: A2, A3, A5, A6, A7, A16.

Consumes:
  - defaults/wordlist.txt        — candidate paths (250), inline fallback 50
  - defaults/oracle_signals.txt  — signal → verdict mapping, inline fallback
  - net/client.SafeClient        — two-boundary scope, governor, bounded retries

Per candidate:
  1. state.check_budget(cost) — if exhausted, stop and report
  2. persist.insert_act(REQUEST, pending)          — WAL open (A16)
  3. state.spend(cost, "oracle:<path>")            — A7 debit
  4. client.get(host, port, path)                  — one GET, scope-checked twice
  5. classify(result, signals, method="GET")       — signal → verdict → act type
  6. persist.record_response(...)                  — WAL close, act + evidence

Signal forms (rev-1):
  "<substring>"     — matches header value, header name, or body prefix
  "<HeaderName>:"   — header-name presence (e.g. "Allow:")
  "<METHOD> <code>" — method + status match (needs method metadata)

sweep() returns a SweepResult. It does NOT emit a roll-up card — that is
stages/s2_confess.py's job (A14; the card belongs to the stage, not the sweep).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from sandan.net.client import ProbeResult, SafeClient


WORDLIST_PATH = "defaults/wordlist.txt"
SIGNALS_PATH = "defaults/oracle_signals.txt"

# Inline fallbacks. Wordlist = 50 (the spec says inline 50; the
# file ships 250). Signals = the same rev-1 map; if the file is missing or
# malformed we use this so the sweep still classifies.
_INLINE_WORDLIST: tuple[str, ...] = (
    "openapi.json", "openapi.yaml", "swagger.json", "swagger.yaml",
    "api-docs", "robots.txt", "sitemap.xml", "health", "healthz", "status",
    "version", "info", "metrics", "docs", "redoc", "admin", "config",
    "settings", "setup", "login", "logout", "signin", "signup", "auth",
    "oauth", "token", "session", "user", "users", "account", "profile",
    "me", "api", "api/health", "api/status", "api/version", "api/info",
    "api/metrics", "api/docs", "api/users", "api/admin", "api/config",
    "graphql", "ws", "events", "manifest.json", "favicon.ico",
    "security.txt", "actuator/health", "actuator/info",
)

_INLINE_SIGNALS: tuple[tuple[str, str, str], ...] = (
    ("uvicorn", "finding", "uvicorn ASGI banner present"),
    ("int_parsing", "finding", "FastAPI/Starlette 422 validation signature"),
    ("Allow:", "gated", "method advertisement header"),
    ("OPTIONS 200", "gated", "OPTIONS probe answered"),
)


class OracleError(Exception):
    pass


@dataclass(frozen=True)
class SignalRule:
    raw: str
    pattern: str
    verdict: str
    note: str
    kind: str                 # "substring" | "header-name" | "method-status"
    method: str | None = None
    status: int | None = None

    def matches(self, result: ProbeResult, *, method: str = "GET") -> bool:
        if self.kind == "header-name":
            name = self.pattern.rstrip(":").lower()
            return any(k.lower() == name for k in result.headers)
        if self.kind == "method-status":
            if method.upper() != (self.method or "").upper():
                return False
            return result.status == self.status
        # substring: header value, header name, or body prefix
        needle = self.pattern.lower()
        for k, v in result.headers.items():
            if needle in k.lower() or needle in (v or "").lower():
                return True
        if result.body_text and self.pattern in result.body_text:
            return True
        return False


@dataclass
class OracleHit:
    path: str
    url: str
    verdict: str              # finding | gated | stub | missing | inconclusive
    act_type: str             # CLAIM | NEGATIVE | DISMISS | REFUSE
    signal: str | None
    status: int | None
    reachable: bool | None
    body_sha256: str | None
    timing_ms: int
    attempts: int
    error: str | None
    method: str = "GET"


@dataclass
class SweepResult:
    host: str
    port: int
    attempted: int = 0
    hits: list[OracleHit] = field(default_factory=list)
    stopped_reason: str | None = None   # None | "budget" | "paused" | "stopped"
    findings: int = 0
    gated: int = 0
    stub: int = 0
    missing: int = 0
    inconclusive: int = 0
    refused: int = 0


# ---------------------------------------------------------------------------
# Loaders (fallback-first)
# ---------------------------------------------------------------------------
def load_wordlist(path: str | Path = WORDLIST_PATH) -> list[str]:
    p = Path(path)
    if not p.exists():
        return list(_INLINE_WORDLIST)
    try:
        out = []
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            out.append(line.lstrip("/"))
        return out or list(_INLINE_WORDLIST)
    except Exception:
        return list(_INLINE_WORDLIST)


_METHOD_STATUS_RE = re.compile(r"^([A-Z]+)\s+(\d{3})$")


def load_signal_table(path: str | Path = SIGNALS_PATH) -> list[SignalRule]:
    p = Path(path)
    rows: list[tuple[str, str, str]] = []
    if p.exists():
        try:
            for raw in p.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                parts = [x.strip() for x in line.split("|")]
                if len(parts) < 2:
                    continue
                sig = parts[0]
                verdict = parts[1].lower()
                note = parts[2] if len(parts) > 2 else ""
                if verdict not in {"finding", "gated", "stub",
                                   "missing", "inconclusive"}:
                    continue
                rows.append((sig, verdict, note))
        except Exception:
            rows = []
    if not rows:
        rows = list(_INLINE_SIGNALS)

    rules: list[SignalRule] = []
    for sig, verdict, note in rows:
        m = _METHOD_STATUS_RE.match(sig)
        if m:
            rules.append(SignalRule(
                raw=sig, pattern=sig, verdict=verdict, note=note,
                kind="method-status",
                method=m.group(1), status=int(m.group(2)),
            ))
        elif sig.endswith(":"):
            rules.append(SignalRule(
                raw=sig, pattern=sig, verdict=verdict, note=note,
                kind="header-name",
            ))
        else:
            rules.append(SignalRule(
                raw=sig, pattern=sig, verdict=verdict, note=note,
                kind="substring",
            ))
    return rules


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
_VERDICT_TO_ACT = {
    "finding": "CLAIM",
    "gated": "NEGATIVE",
    "stub": "NEGATIVE",
    "missing": "DISMISS",
    "inconclusive": "NEGATIVE",
}


def classify(result: ProbeResult, rules: list[SignalRule], *,
             method: str = "GET") -> tuple[str, str, str | None, str]:
    """Return (verdict, act_type, matched_signal_raw, note).

    On no signal match: derive from reachability + status so the act is
    always honest (A5: negatives carry a method).
    """
    # First matching rule wins; the signal table is ordered.
    for rule in rules:
        if rule.matches(result, method=method):
            return (
                rule.verdict,
                _VERDICT_TO_ACT[rule.verdict],
                rule.raw,
                rule.note,
            )

    if result.reachable is True:
        if result.status is not None and 200 <= result.status < 300:
            return ("finding", "CLAIM", None, "path reachable, no signal match")
        return ("missing", "DISMISS", None,
                f"path returned {result.status}, no signal match")
    if result.reachable is False:
        return ("inconclusive", "NEGATIVE", None,
                "transport failure, no signal match")
    return ("inconclusive", "NEGATIVE", None,
            "timeout after retries, no signal match")


# ---------------------------------------------------------------------------
# Sweep
# ---------------------------------------------------------------------------
def sweep(
    client: SafeClient,
    persist,
    state,
    host: str,
    port: int,
    *,
    paths: list[str] | None = None,
    path_prefix: str = "",
    cost_per_attempt: float = 1.0,
) -> SweepResult:
    """Run one oracle sweep. Per-request WAL only; card belongs to s2_confess."""
    candidates = paths if paths is not None else load_wordlist()
    rules = load_signal_table()
    result = SweepResult(host=host, port=port)

    for raw_path in candidates:
        if state.stopped:
            result.stopped_reason = "stopped"
            break
        if state.paused:
            result.stopped_reason = "paused"
            break
        if not state.check_budget(cost_per_attempt):
            result.stopped_reason = "budget"
            break

        path = raw_path if raw_path.startswith("/") else "/" + raw_path
        if path_prefix:
            path = path_prefix.rstrip("/") + path
        url = _build_probe_url(host, port, path)

        # 1. WAL open (A16)
        request_id = persist.insert_act(
            stage=state.stage,
            act_type="REQUEST",
            entry=url,
            status="pending",
            evidence={
                "method": "GET", "path": path, "host": host, "port": port,
                "action": "oracle-sweep",
            },
        )

        # 2. A7 debit (state.spend will not raise; persist may degrade)
        try:
            state.spend(cost_per_attempt, f"oracle:{path}")
        except Exception as e:  # noqa: BLE001 — budget race
            persist.record_response(
                request_id, stage=state.stage, act_type="REFUSE", entry=url,
                status="done", request_status="refused",
                evidence={"reason": f"spend-failed:{type(e).__name__}"},
            )
            result.stopped_reason = "budget"
            break

        # 3. One GET (scope twice, governor, bounded retries)
        probe = client.get(host, port, path=path)

        # 4. Classify
        verdict, act_type, matched, note = classify(probe, rules, method="GET")

        # 5. WAL close (A16). Cards are s2's job — none here.
        '''persist.record_response(
            request_id, stage=state.stage, act_type=act_type, entry=url,
            status="done",
            request_status=("refused" if probe.refused_at else "done"),
            evidence={
                "path": path,
                "url": url,
                "method": "GET",
                "reachable": probe.reachable,
                "status": probe.status,
                "signal": matched,
                "verdict": verdict,
                "note": note,
                "attempts": probe.attempts,
                "timing_ms": probe.timing_ms,
                "body_sha256": probe.body_sha256,
                "body_bytes": probe.body_bytes,
                "error": probe.error,
                "refused_at": probe.refused_at,
                "redirect_target": probe.redirect_target,
                "truncated": probe.truncated,
            },
        )'''

        persist.record_response(
            request_id, stage=state.stage, act_type=act_type, entry=url,
            status="done",
            request_status=("refused" if probe.refused_at else "done"),
            evidence={
                "claim": f"{verdict}: GET {path} -> "
                         f"{probe.status if probe.status is not None else 'no-status'}"
                         f"{' (' + matched + ')' if matched else ''}",
                "path": path,
                "url": url,
                "method": "GET",
                "reachable": probe.reachable,
                "status": probe.status,
                "signal": matched,
                "verdict": verdict,
                "note": note,
                "attempts": probe.attempts,
                "timing_ms": probe.timing_ms,
                "body_sha256": probe.body_sha256,
                "body_bytes": probe.body_bytes,
                "error": probe.error,
                "refused_at": probe.refused_at,
                "redirect_target": probe.redirect_target,
                "truncated": probe.truncated,
            },
        )

        result.attempted += 1
        result.hits.append(OracleHit(
            path=path, url=url, verdict=verdict, act_type=act_type,
            signal=matched, status=probe.status, reachable=probe.reachable,
            body_sha256=probe.body_sha256, timing_ms=probe.timing_ms,
            attempts=probe.attempts, error=probe.error,
        ))
        if probe.refused_at:
            result.refused += 1
        elif verdict == "finding":
            result.findings += 1
        elif verdict == "gated":
            result.gated += 1
        elif verdict == "stub":
            result.stub += 1
        elif verdict == "missing":
            result.missing += 1
        else:
            result.inconclusive += 1

    return result


def _build_probe_url(host: str, port: int, path: str) -> str:
    if port == 443:
        return f"https://{host}{path}"
    if port == 80:
        return f"http://{host}{path}"
    return f"http://{host}:{port}{path}"