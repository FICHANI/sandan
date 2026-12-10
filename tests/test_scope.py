"""tests/test_scope.py — out-of-scope, redirects, empty scope."""
from __future__ import annotations

import pytest


# -- empty scope ----------------------------------------------------------
def test_empty_scope_refuses(scope_empty):
    from sandan.security import scope as scope_mod
    scope_mod.PENDING_ACTS.clear()
    ok, reason = scope_empty.check("anything", 80)
    assert not ok and reason == "empty-scope"
    buffered = scope_mod.drain_pending_acts()
    assert any(a["act_type"] == "REFUSE" for a in buffered)


def test_empty_scope_refuses_resolved(scope_empty):
    from sandan.security import scope as scope_mod
    scope_mod.PENDING_ACTS.clear()
    ok, reason = scope_empty.check_resolved("anything", "10.0.0.1", 80)
    assert not ok and reason == "empty-scope"


# -- matching rules -------------------------------------------------------
def test_host_match(scope_simple):
    ok, reason = scope_simple.check("target.internal", 8080)
    assert ok and reason == "ok"


def test_host_case_insensitive(scope_simple):
    ok, _ = scope_simple.check("TARGET.INTERNAL", 8080)
    assert ok


def test_port_mismatch(scope_simple):
    ok, reason = scope_simple.check("target.internal", 80)
    assert not ok
    assert "not-in-scope" in reason


def test_host_mismatch(scope_simple):
    ok, reason = scope_simple.check("other.host", 8080)
    assert not ok


def test_subdomain_matches(scope_simple):
    # Rule host="target.internal"; a.foo.target.internal should match
    ok, _ = scope_simple.check("a.target.internal", 8080)
    assert ok


# -- CIDR-only rules ------------------------------------------------------
def test_cidr_only_deferred_at_stage():
    from sandan.security.scope import Scope, Rule
    rules = [Rule(host=None, cidr="10.0.0.0/24", ports=[80])]
    scope = Scope(rules)
    ok, reason = scope.check("unknown-host", 80)
    assert ok and reason == "ok-cidr-deferred"


def test_cidr_check_resolved_hit():
    from sandan.security.scope import Scope, Rule
    rules = [Rule(host=None, cidr="10.0.0.0/24", ports=[80])]
    scope = Scope(rules)
    ok, reason = scope.check_resolved("unknown-host", "10.0.0.5", 80)
    assert ok and reason == "ok"


def test_cidr_check_resolved_miss():
    from sandan.security import scope as scope_mod
    from sandan.security.scope import Scope, Rule
    rules = [Rule(host=None, cidr="10.0.0.0/24", ports=[80])]
    scope = Scope(rules)
    scope_mod.PENDING_ACTS.clear()
    ok, reason = scope.check_resolved("unknown-host", "192.168.1.1", 80)
    assert not ok
    assert "ip-or-port-not-in-scope" in reason


# -- redirects ------------------------------------------------------------
def test_redirect_url_in_scope(scope_simple):
    ok, _ = scope_simple.check_url("http://target.internal:8080/foo")
    assert ok


def test_redirect_url_out_of_scope(scope_simple):
    from sandan.security import scope as scope_mod
    scope_mod.PENDING_ACTS.clear()
    ok, _ = scope_simple.check_url("http://evil.example:8080/foo")
    assert not ok


def test_redirect_default_port_http(scope_simple):
    # No explicit port -> port 80. Rule only has 8080, so no match.
    ok, _ = scope_simple.check_url("http://target.internal/foo")
    assert not ok


def test_redirect_default_port_https(scope_simple):
    # No explicit port -> port 443. Rule only has 8080, so no match.
    ok, _ = scope_simple.check_url("https://target.internal/foo")
    assert not ok


# -- load fallbacks -------------------------------------------------------
def test_scope_missing_refuses(tmp_path):
    from sandan.security import scope as scope_mod
    scope_mod.PENDING_ACTS.clear()
    rules = scope_mod._load_rules(tmp_path / "missing.yaml", persist=None)
    assert rules == []
    assert any(a["act_type"] == "REFUSE"
               for a in scope_mod.drain_pending_acts())


def test_scope_bad_ports_entry_skipped(tmp_path):
    from sandan.security import scope as scope_mod
    p = tmp_path / "scope.yaml"
    p.write_text(
        "authorized:\n"
        "  - host: good.host\n"
        "    ports: [8080]\n"
        "  - host: bad.host\n"
        "    ports: [99999]\n"
    )
    scope_mod.PENDING_ACTS.clear()
    rules = scope_mod._load_rules(p, persist=None)
    assert len(rules) == 1
    assert rules[0].host == "good.host"
    # DEFAULT-REPAIRED for the bad entry
    acts = scope_mod.drain_pending_acts()
    assert any(a["act_type"] == "DEFAULT-REPAIRED" for a in acts)