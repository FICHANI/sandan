"""
Every default file is validated at boot. Invalid files are replaced
 from inline constant, and DEFAULT-REPAIRED act is emitted.
Most module-level fallbacks do not emit acts (they just fall back inline).
The two that DO emit via resume.boot are covered at the resume level: axioms and scope.
"""
from __future__ import annotations

import pytest

from tests.conftest import make_bulletproof_defaults


# -- config ---------------------------------------------------------------
def test_config_missing_falls_to_hardcoded(tmp_path, monkeypatch):
    from sandan import config as config_mod
    monkeypatch.delenv("SANDAN_BIND", raising=False)
    monkeypatch.delenv("SANDAN_CONFIG", raising=False)
    monkeypatch.delenv("SANDAN_SCOPE", raising=False)
    monkeypatch.delenv("SANDAN_TOKEN_FILE", raising=False)
    monkeypatch.delenv("SANDAN_LOG_LEVEL", raising=False)
    config_mod.PENDING_ACTS.clear()
    cfg = config_mod.load_config(str(tmp_path / "nonexistent.yaml"))
    assert cfg["rate"] == 8
    assert cfg["timeout"] == 10
    assert cfg["bind"] == "127.0.0.1"


def test_config_corrupt_falls_to_hardcoded(tmp_path, monkeypatch):
    from sandan import config as config_mod
    monkeypatch.delenv("SANDAN_BIND", raising=False)
    monkeypatch.delenv("SANDAN_CONFIG", raising=False)
    config_mod.PENDING_ACTS.clear()
    p = tmp_path / "config.yaml"
    p.write_text(":::[not yaml")
    cfg = config_mod.load_config(str(p))
    assert cfg["rate"] == 8


def test_config_env_invalid_falls_back(tmp_path, monkeypatch):
    """Invalid env value gets repaired by _validate, DEFAULT-REPAIRED emitted."""
    from sandan import config as config_mod
    monkeypatch.delenv("SANDAN_BIND", raising=False)
    monkeypatch.delenv("SANDAN_CONFIG", raising=False)
    monkeypatch.setenv("SANDAN_LOG_LEVEL", "INVALID_LEVEL")
    p = tmp_path / "config.yaml"
    p.write_text("bind: 127.0.0.1\nrate: 4\n")
    config_mod.PENDING_ACTS.clear()
    cfg = config_mod.load_config(str(p))
    assert cfg["rate"] == 4
    assert cfg["log_level"] == "INFO"   # invalid -> repaired to INFO
    acts = config_mod.drain_pending_acts()
    assert any(a["entry"] == "log_level" for a in acts)


# -- scope ----------------------------------------------------------------
def test_scope_missing_falls_to_empty(tmp_path):
    from sandan.security import scope as scope_mod
    scope_mod.PENDING_ACTS.clear()
    rules = scope_mod._load_rules(tmp_path / "missing.yaml", persist=None)
    assert rules == []
    buffered = scope_mod.drain_pending_acts()
    assert any(a["act_type"] == "REFUSE" for a in buffered)


def test_scope_corrupt_falls_to_empty(tmp_path):
    """Truly invalid YAML (real parse error) -> empty scope + REFUSE act."""
    from sandan.security import scope as scope_mod
    scope_mod.PENDING_ACTS.clear()
    p = tmp_path / "scope.yaml"
    p.write_text("[unclosed")           # genuine YAMLSyntaxError
    rules = scope_mod._load_rules(p, persist=None)
    assert rules == []
    buffered = scope_mod.drain_pending_acts()
    assert any(a["act_type"] == "REFUSE" for a in buffered)


# -- wordlist / signals / corpus / field lists ----------------------------
def test_wordlist_missing_uses_inline(tmp_path):
    from sandan.net.oracles import load_wordlist, _INLINE_WORDLIST
    wl = load_wordlist(tmp_path / "missing.txt")
    assert len(wl) == len(_INLINE_WORDLIST)
    assert "openapi.json" in wl


def test_signals_missing_uses_inline(tmp_path):
    from sandan.net.oracles import load_signal_table, _INLINE_SIGNALS
    rules = load_signal_table(tmp_path / "missing.txt")
    assert len(rules) == len(_INLINE_SIGNALS)


def test_decoy_corpus_missing_degraded(tmp_path):
    from sandan.term.decoy_classifier import DecoyClassifier
    c = DecoyClassifier.from_file(tmp_path / "missing.txt")
    assert c.degraded is True


def test_field_lists_missing_use_inline(tmp_path):
    from sandan.stages.s4_field import _load_field_list, _INLINE_REAL, _INLINE_DECOY
    real = _load_field_list(tmp_path / "missing_real.txt", _INLINE_REAL)
    decoy = _load_field_list(tmp_path / "missing_decoy.txt", _INLINE_DECOY)
    assert len(real) == len(_INLINE_REAL)
    assert len(decoy) == len(_INLINE_DECOY)


# -- resume-level repairs (DEFAULT-REPAIRED) ------------------------------
def test_resume_repairs_missing_axioms(tmp_path, monkeypatch):
    from sandan.core import resume
    # Only scope.yaml present; no axioms.txt.
    make_bulletproof_defaults(tmp_path, with_axioms=False)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.chdir(tmp_path)
    cfg = {
        "token_file": str(data / "token"),
        "scope_file": str(tmp_path / "defaults" / "scope.yaml"),
    }
    persist, report = resume.boot(cfg)
    assert persist is not None
    try:
        rows = persist.conn.execute(
            "SELECT act_type, entry FROM acts WHERE act_type='DEFAULT-REPAIRED'"
        ).fetchall()
        entries = {r["entry"] for r in rows}
        assert "axioms" in entries
    finally:
        persist.close()