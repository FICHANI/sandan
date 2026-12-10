"""tests/test_oracles.py — signal table → verdict mapping (A2, A3)."""
from __future__ import annotations

import pytest


def _rules():
    from sandan.net.oracles import load_signal_table
    return load_signal_table("defaults/oracle_signals.txt")


def _probe(**kw):
    from sandan.net.client import ProbeResult
    p = ProbeResult(host="x", port=80, path="/")
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def test_shipped_signals_load():
    rules = _rules()
    assert len(rules) >= 4
    kinds = {r.kind for r in rules}
    assert "header-name" in kinds  # Allow:
    assert "method-status" in kinds  # OPTIONS 200
    assert "substring" in kinds  # uvicorn, int_parsing


def test_uvicorn_banner_is_finding():
    from sandan.net.oracles import classify
    p = _probe(headers={"server": "uvicorn"}, status=200, reachable=True)
    verdict, act, sig, _ = classify(p, _rules(), method="GET")
    assert sig == "uvicorn"
    assert verdict == "finding"
    assert act == "CLAIM"


def test_int_parsing_body_is_finding():
    from sandan.net.oracles import classify
    p = _probe(
        headers={}, status=422, reachable=True,
        body_text='{"detail": [{"type": "int_parsing"}]}',
    )
    verdict, act, sig, _ = classify(p, _rules(), method="GET")
    assert sig == "int_parsing"
    assert verdict == "finding"


def test_allow_header_is_gated():
    from sandan.net.oracles import classify
    p = _probe(headers={"allow": "GET, OPTIONS"}, status=405, reachable=True)
    verdict, _, sig, _ = classify(p, _rules(), method="GET")
    assert sig == "Allow:"
    assert verdict == "gated"


def test_options_200_with_allow_still_hits_allow_first():
    from sandan.net.oracles import classify
    p = _probe(headers={"allow": "GET, OPTIONS"}, status=200, reachable=True)
    verdict, _, sig, _ = classify(p, _rules(), method="OPTIONS")
    assert sig == "Allow:"   # Allow rule fires before OPTIONS 200


def test_options_200_no_allow_hits_method_rule():
    from sandan.net.oracles import classify
    p = _probe(headers={}, status=200, reachable=True)
    verdict, _, sig, _ = classify(p, _rules(), method="OPTIONS")
    assert sig == "OPTIONS 200"
    assert verdict == "gated"


def test_options_200_rule_not_matched_on_get():
    from sandan.net.oracles import classify
    p = _probe(headers={}, status=200, reachable=True)
    verdict, _, sig, _ = classify(p, _rules(), method="GET")
    assert sig is None
    # reachable + 2xx + no signal -> finding
    assert verdict == "finding"


def test_404_no_signal_is_missing():
    from sandan.net.oracles import classify
    p = _probe(headers={}, status=404, reachable=True, body_text="")
    verdict, act, sig, _ = classify(p, _rules(), method="GET")
    assert sig is None
    assert verdict == "missing"
    assert act == "DISMISS"


def test_timeout_is_inconclusive():
    from sandan.net.oracles import classify
    p = _probe(reachable=None)
    verdict, act, _, _ = classify(p, _rules(), method="GET")
    assert verdict == "inconclusive"
    assert act == "NEGATIVE"


def test_connect_refused_is_inconclusive():
    from sandan.net.oracles import classify
    p = _probe(reachable=False)
    verdict, _, _, _ = classify(p, _rules(), method="GET")
    assert verdict == "inconclusive"


def test_corrupt_signals_file_falls_back(tmp_path):
    from sandan.net.oracles import load_signal_table, _INLINE_SIGNALS
    p = tmp_path / "signals.txt"
    p.write_text(":::not a valid signal table:::")  # no lines match
    rules = load_signal_table(p)
    assert len(rules) == len(_INLINE_SIGNALS)


def test_wordlist_strips_leading_slash(tmp_path):
    from sandan.net.oracles import load_wordlist
    p = tmp_path / "wordlist.txt"
    p.write_text("/openapi.json\n/api/health\n")
    wl = load_wordlist(p)
    assert "openapi.json" in wl
    assert "api/health" in wl
    assert not any(w.startswith("/") for w in wl)