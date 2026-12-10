"""
Owner: net/baseline.py. Axioms: A1, A2, A5, A13, A14, A16.

Sequence:
  1. WAL open: insert REQUEST act (status=pending), fsync (via persist).
  2. ONE safe GET via net/client.SafeClient — scope at second boundary,
     governor rate + host concurrency, bounded retries.
  3. Build baseline from the result: catch-all sha256, headers, status,
     timing, attempts.
  4. WAL close: persist.record_response(...) with the CLAIM / NEGATIVE /
     REQUEST-REFUSED / REJECT act type, in the same transaction as the
     baseline-derived node/coverage inserts (via persist methods).
  5. Write nodes + coverage rows.

A5 (negative is a claim with a method): a NEGATIVE act carries the method
statement. A14 (verbose evidence): the baseline is in the response act's
evidence. A16 (WAL before act): step 1 precedes step 2.

"Safe GET" means:
  - GET method only, `/` path by default
  - no Cookie, no Authorization, no body
  - Accept-Encoding: identity (no compression)
  - body read up to cfg["max_input_bytes"]; truncation is noted
  - redirects recorded, never followed (caller decides)
  - respects scope and governor (via SafeClient)
"""

from __future__ import annotations

from sandan.net.client import ProbeResult, SafeClient, _build_url


_METHOD_LABEL = "single GET with {timeout}s timeout, {retries} retries"


def probe(client: SafeClient, persist, state, host: str, port: int, *,
          path: str = "/", scheme: str | None = None) -> dict:
    """One safe GET, then baseline. Returns a render-ready act dict."""
    url = _build_url(host, port, path, scheme)

    # 1. WAL open: request act pending, fsync (persist.insert_act does this)
    request_id = persist.insert_act(
        stage=state.stage,
        act_type="REQUEST",
        entry=url,
        status="pending",
        evidence={
            "method": "GET",
            "path": path,
            "host": host,
            "port": port,
            "action": "baseline",
            "safe": True,
        },
    )


    try:
        state.spend(1.0, "baseline")
    except Exception:
        persist.record_response(
            request_id, stage=state.stage, act_type="REFUSE", entry=url,
            status="done", request_status="refused",
            evidence={"reason": "spend-failed", "action": "baseline"},
        )
        return {"act_type": "REFUSE", "entry": url,
                "evidence": {"reason": "spend-failed"},
                "baseline": {}, "result": None}

    # 2. ONE safe GET
    result = client.get(host, port, path=path, scheme=scheme)

    # 3. Build baseline from the result
    baseline = _baseline_dict(result)

    # 4. WAL close + act classification
    cfg = getattr(client, "_cfg", {}) or {}
    act_type, verdict = _classify(result, cfg)

    if result.refused_at == "scope-host":
        # No network attempted. Scope already emitted REFUSE at the client
        # boundary (scope.check with context="client"). Do not double-emit.
        persist.record_response(
            request_id,
            stage=state.stage,
            act_type="REQUEST-REFUSED",
            entry=url,
            status="done",
            request_status="refused",
            evidence=baseline,
        )
    else:
        persist.record_response(
            request_id,
            stage=state.stage,
            act_type=act_type,
            entry=url,
            status="done",
            request_status="done",
            evidence=baseline,
        )

    # 5. Nodes + coverage (via persist, sole storage owner)
    persist.insert_node(
        host=host, port=port,
        banner=baseline.get("banner"),
        fingerprint=baseline.get("fingerprint"),
        confidence=baseline.get("confidence"),
        provenance="baseline",
    )
    persist.insert_coverage(entry=url, checked=True, verdict=verdict)

    return {
        "act_type": act_type,
        "entry": url,
        "evidence": baseline,
        "baseline": baseline,
        "result": result,
    }


def _classify(result: ProbeResult, cfg: dict) -> tuple[str, str]:
    """Return (act_type, coverage_verdict)."""
    if result.refused_at == "scope-host":
        return ("REQUEST-REFUSED", "refused")
    if result.refused_at == "scope-ip":
        return ("REFUSE", "refused")
    if result.reachable is True:
        return ("CLAIM", "reachable")
    if result.reachable is False:
        return ("NEGATIVE", "unreachable")
    return ("NEGATIVE", "inconclusive")


def _baseline_dict(result: ProbeResult) -> dict:
    return {
        "host": result.host,
        "port": result.port,
        "path": result.path,
        "url": result.url,
        "ip": result.ip,
        "reachable": result.reachable,
        "status": result.status,
        "banner": result.headers.get("server"),
        "fingerprint": _fingerprint(result.headers),
        "confidence": _confidence(result),
        "catch_all_sha256": result.body_sha256,
        "body_bytes": result.body_bytes,
        "headers": dict(result.headers),
        "timing_ms": result.timing_ms,
        "attempts": result.attempts,
        "error": result.error,
        "refused_at": result.refused_at,
        "truncated": result.truncated,
        "redirect_target": result.redirect_target,
        "method": _METHOD_LABEL,
    }


def _fingerprint(headers: dict) -> str | None:
    keys = ("server", "x-powered-by", "x-aspnet-version",
            "x-generator", "x-drupal-cache")
    parts = [f"{k}={headers[k]}" for k in keys if k in headers]
    return ";".join(parts) if parts else None


def _confidence(result: ProbeResult) -> float:
    if result.refused_at:
        return 0.0
    if result.reachable is True:
        return 1.0
    if result.reachable is False:
        return 1.0  # conclusive failure
    return 0.5      # inconclusive