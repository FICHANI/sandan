"""
Owner: config.py. Axioms: A10, A8.

Fallback order:
  1. defaults/config.yaml (or SANDAN_CONFIG path)
  2. environment variables (validated at boot)
  3. hardcoded validated dict (HARDCODED below)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

try:
    import yaml
except Exception:  # pragma: no cover - PyYAML is a required dep
    yaml = None


class ConfigRefusal(Exception):
    """Boot-refusing configuration error (spec §6.1). Emits REFUSE at boot."""

# Hardcoded validated fallback. Mirror defaults/config.yaml exactly.
# test_bulletproof.py verifies the mirror.
HARDCODED: dict[str, Any] = {
    "bind": "127.0.0.1",
    "port": 8000,
    "allow_remote_bind": False,
    "tls_cert_path": None,
    "tls_key_path": None,
    "token_file": "data/token",
    "config_path": "defaults/config.yaml",
    "scope_file": "defaults/scope.yaml",
    "log_level": "INFO",
    "rate": 8,
    "timeout": 10,
    "retries": 3,
    "per_host_concurrency": 1,
    "redirects_followed": False,
    "snapshot_s": 30,
    "total_budget": 500000,
    "stage1_required": True,
    "max_input_bytes": 1048576,
    "allowed_origins": ["http://127.0.0.1:8000", "http://localhost:8000"],
    "operator_roles": ["operator"],
}

# Env var -> config key. SANDAN_CONFIG is special: it selects the load path.
_ENV_OVERRIDES = {
    "SANDAN_BIND": "bind",
    "SANDAN_TOKEN_FILE": "token_file",
    "SANDAN_SCOPE": "scope_file",
    "SANDAN_LOG_LEVEL": "log_level",
}

_LOOPBACK = {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}

PENDING_ACTS: list[dict] = []


def _repair(key: str, reason: str, value: Any = None) -> None:
    PENDING_ACTS.append({
        "stage": 0,
        "act_type": "DEFAULT-REPAIRED",
        "entry": key,
        "status": "done",
        "evidence": {"reason": reason, "value": value},
    })


def drain_pending_acts() -> list[dict]:
    """Return buffered repair events and clear the buffer."""
    global PENDING_ACTS
    acts, PENDING_ACTS = PENDING_ACTS, []
    return acts


def _coerce_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in {"1", "true", "yes", "on"}
    return bool(v)


def _coerce_int(v: Any) -> int:
    return int(v)


def _coerce_str(v: Any) -> str:
    return str(v)


_COERCERS = {
    "allow_remote_bind": _coerce_bool,
    "redirects_followed": _coerce_bool,
    "stage1_required": _coerce_bool,
    "rate": _coerce_int,
    "timeout": _coerce_int,
    "retries": _coerce_int,
    "per_host_concurrency": _coerce_int,
    "snapshot_s": _coerce_int,
    "max_input_bytes": _coerce_int,
    "port": _coerce_int,
    "bind": _coerce_str,
    "token_file": _coerce_str,
    "scope_file": _coerce_str,
    "log_level": _coerce_str,
}


def _load_yaml(path: str) -> dict | None:
    if yaml is None:
        _repair("config", "pyyaml-missing")
        return None
    p = Path(path)
    if not p.exists():
        _repair("config", "missing-file", path)
        return None
    try:
        with p.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if not isinstance(data, dict):
            _repair("config", "not-a-mapping", path)
            return None
        return data
    except Exception as e:
        _repair("config", f"yaml-error:{type(e).__name__}", path)
        return None


def load_config(path: str | None = None) -> dict[str, Any]:
    chosen = path or os.environ.get("SANDAN_CONFIG") or HARDCODED["config_path"]
    raw = _load_yaml(chosen)
    if raw is None:
        raw = dict(HARDCODED)

    cfg: dict[str, Any] = dict(HARDCODED)
    cfg.update({k: v for k, v in raw.items() if k in HARDCODED})
    cfg["config_path"] = chosen

    # 1. Apply env overrides, validated.
    for env_key, cfg_key in _ENV_OVERRIDES.items():
        if env_key not in os.environ:
            continue
        raw_val = os.environ[env_key]
        coerce = _COERCERS.get(cfg_key, _coerce_str)
        try:
            cfg[cfg_key] = coerce(raw_val)
        except Exception:
            _repair(cfg_key, "env-invalid", raw_val)
            # fall back to file/hardcoded value already in cfg

    # 2. Validate.
    return _validate(cfg)


def _validate(cfg: dict[str, Any]) -> dict[str, Any]:
    try:
        rate = int(cfg.get("rate", 8))
    except Exception:
        rate = 8
    if rate > 8:
        _repair("rate", "above-operational-cap", rate)
        rate = 8
    if rate < 1:
        _repair("rate", "below-minimum", rate)
        rate = 1
    cfg["rate"] = rate

    # bounded ints
    for key, minimum in (
        ("timeout", 1), ("retries", 0), ("snapshot_s", 1),
        ("per_host_concurrency", 1), ("max_input_bytes", 1),
    ):
        try:
            val = int(cfg.get(key, HARDCODED[key]))
        except Exception:
            _repair(key, "invalid-int", cfg.get(key))
            val = HARDCODED[key]
        if val < minimum:
            _repair(key, "below-minimum", val)
            val = minimum
        cfg[key] = val

    # port
    try:
        port = int(cfg.get("port", 8000))
    except Exception:
        _repair("port", "invalid-int", cfg.get("port"))
        port = 8000
    if not (1 <= port <= 65535):
        _repair("port", "out-of-range", port)
        port = 8000
    cfg["port"] = port

    # budget_total (float; A7 ceiling)	
    try:
        budget_total = float(cfg.get("budget_total", 10000000.0))
    except Exception:
        _repair("budget_total", "invalid-float", cfg.get("budget_total"))
        budget_total = 10000000.0
    if budget_total < 1.0:
        _repair("budget_total", "below-minimum", budget_total)
        budget_total = 1.0
    cfg["budget_total"] = budget_total

    # bind / remote bind
    bind = str(cfg.get("bind", "127.0.0.1"))
    cfg["bind"] = bind
    remote = _coerce_bool(cfg.get("allow_remote_bind", False))
    cfg["allow_remote_bind"] = remote
    cert = cfg.get("tls_cert_path")
    key = cfg.get("tls_key_path")
    if bind not in _LOOPBACK:
        if not remote:
            raise ConfigRefusal(
                f"non-loopback bind {bind!r} requires allow_remote_bind: true"
            )
        if not cert or not key:
            raise ConfigRefusal(
                "allow_remote_bind requires tls_cert_path and tls_key_path"
            )

    # origins must include the bound port
    origins = cfg.get("allowed_origins") or []
    if not isinstance(origins, list):
        _repair("allowed_origins", "not-a-list", origins)
        origins = []
    expected = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    if not expected.issubset(set(map(str, origins))):
        _repair("allowed_origins", "port-mismatch", port)
        for o in sorted(expected):
            if o not in origins:
                origins.append(o)
    cfg["allowed_origins"] = [str(o) for o in origins]

    # operator roles (single operator)
    roles = cfg.get("operator_roles")
    if not isinstance(roles, list) or not roles:
        _repair("operator_roles", "invalid", roles)
        roles = ["operator"]
    cfg["operator_roles"] = [str(r) for r in roles]

    # log level
    levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
    lvl = str(cfg.get("log_level", "INFO")).upper()
    if lvl not in levels:
        _repair("log_level", "invalid", cfg.get("log_level"))
        lvl = "INFO"
    cfg["log_level"] = lvl

    cfg["redirects_followed"] = _coerce_bool(cfg.get("redirects_followed", False))
    cfg["stage1_required"] = _coerce_bool(cfg.get("stage1_required", True))
    return cfg