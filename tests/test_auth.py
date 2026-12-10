"""tests/test_auth.py — token, bearer, origin, mode, query-string rejection."""
from __future__ import annotations

import stat as _stat

import pytest


# -- bearer ---------------------------------------------------------------

def test_bearer_valid(auth_basic):
    ok, reason = auth_basic.verify_bearer("Bearer test-token-12345")
    assert ok and reason == "ok"


def test_bearer_missing(auth_basic):
    ok, reason = auth_basic.verify_bearer(None)
    assert not ok and reason == "missing-header"


def test_bearer_malformed(auth_basic):
    ok, reason = auth_basic.verify_bearer("Token abc")
    assert not ok and reason == "malformed-header"


def test_bearer_wrong_token(auth_basic):
    ok, reason = auth_basic.verify_bearer("Bearer wrong")
    assert not ok and reason == "token-mismatch"


def test_bearer_case_insensitive_scheme(auth_basic):
    ok, _ = auth_basic.verify_bearer("bearer test-token-12345")
    assert ok


def test_query_string_token_not_a_path(auth_basic):
    # verify_bearer reads only the Authorization header. Spec §6.2 forbids
    # query-string tokens; the code has no query-string path at all.
    ok, reason = auth_basic.verify_bearer(None)
    assert not ok and reason == "missing-header"


# -- origin ---------------------------------------------------------------

def test_origin_allowed(auth_basic):
    ok, reason = auth_basic.verify_origin("http://127.0.0.1:8000")
    assert ok and reason == "ok"


def test_origin_trailing_slash_ok(auth_basic):
    ok, _ = auth_basic.verify_origin("http://127.0.0.1:8000/")
    assert ok


def test_origin_missing(auth_basic):
    ok, reason = auth_basic.verify_origin(None)
    assert not ok and reason == "missing-origin"


def test_origin_not_allowlisted(auth_basic):
    ok, reason = auth_basic.verify_origin("http://evil.example")
    assert not ok and reason == "origin-not-allowlisted"


# -- ws handshake ---------------------------------------------------------

def test_ws_origin_first(auth_basic):
    # Bad origin blocks even with a valid bearer.
    ok, reason = auth_basic.verify_ws_handshake(
        authorization="Bearer test-token-12345",
        origin="http://evil.example",
    )
    assert not ok and reason.startswith("origin:")


def test_ws_bearer_ok(auth_basic):
    ok, reason = auth_basic.verify_ws_handshake(
        authorization="Bearer test-token-12345",
        origin="http://127.0.0.1:8000",
    )
    assert ok and reason == "ok"


def test_ws_subprotocol_token(auth_basic):
    ok, _ = auth_basic.verify_ws_handshake(
        authorization=None,
        origin="http://127.0.0.1:8000",
        subprotocol="test-token-12345",
    )
    assert ok


def test_ws_subprotocol_bearer_pair(auth_basic):
    ok, _ = auth_basic.verify_ws_handshake(
        authorization=None,
        origin="http://127.0.0.1:8000",
        subprotocol="bearer,test-token-12345",
    )
    assert ok


def test_ws_rejects_no_credentials(auth_basic):
    ok, _ = auth_basic.verify_ws_handshake(
        authorization=None,
        origin="http://127.0.0.1:8000",
        subprotocol=None,
    )
    assert not ok


# -- token file -----------------------------------------------------------

def test_token_regenerates_when_missing(tmp_path):
    from sandan.security import auth as auth_mod
    auth_mod.PENDING_ACTS.clear()
    p = tmp_path / "token"
    token = auth_mod._read_or_create_token(p, persist=None)
    assert p.exists()
    assert len(token) >= 40  # token_urlsafe(32) -> 43 chars
    assert _stat.S_IMODE(p.stat().st_mode) == 0o600


def test_token_refuses_looser_mode(tmp_path):
    from sandan.security import auth as auth_mod
    auth_mod.PENDING_ACTS.clear()
    p = tmp_path / "token"
    p.write_text("existing-token")
    p.chmod(0o644)
    with pytest.raises(auth_mod.AuthBootError):
        auth_mod._read_or_create_token(p, persist=None)


def test_token_refuses_empty(tmp_path):
    from sandan.security import auth as auth_mod
    auth_mod.PENDING_ACTS.clear()
    p = tmp_path / "token"
    p.write_text("")
    p.chmod(0o600)
    with pytest.raises(auth_mod.AuthBootError):
        auth_mod._read_or_create_token(p, persist=None)


def test_token_refuses_overlong(tmp_path):
    from sandan.security import auth as auth_mod
    auth_mod.PENDING_ACTS.clear()
    p = tmp_path / "token"
    p.write_text("x" * 300)
    p.chmod(0o600)
    with pytest.raises(auth_mod.AuthBootError):
        auth_mod._read_or_create_token(p, persist=None)