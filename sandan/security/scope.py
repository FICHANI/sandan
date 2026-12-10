"""
Owner: security/scope.py. Axioms: A10, A13.

Contracts:
  - defaults/scope.yaml. Missing or invalid -> empty scope + REFUSE act; boot succeeds.
    Empty scope -> every network action refuses.
  - Match hosts, CIDRs, and ports.
  - Called twice: 
    at stage entry (host literal) and by net/client.py (resolved IP vs CIDR + hostname re-check), two boundaries.
  - Redirect targets re-checked here before any follow.
  - Out-of-scope writes a REFUSE act.

Load semantics (fallback-first, defaults ship working):
  - File missing:        empty scope, REFUSE act with reason=missing.
  - File unreadable:     empty scope, REFUSE act with reason=unreadable.
  - Wrong structure:     empty scope, REFUSE act with reason=structure.
  - Individual bad rule: skipped, DEFAULT-REPAIRED act per entry; boot succeeds.
  - File present, authorized empty list: empty scope, no act (shipped default).

The "Refuse boot with REFUSE act" fallback in spec §7 is not exercised:
  empty scope is always a valid safe default (spec §6.5).
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    import yaml
except Exception:  # pragma: no cover - PyYAML is a required dep
    yaml = None


PENDING_ACTS: list[dict] = []


def _buffer_act(**kwargs) -> None:
    PENDING_ACTS.append(kwargs)


def drain_pending_acts() -> list[dict]:
    global PENDING_ACTS
    acts, PENDING_ACTS = PENDING_ACTS, []
    return acts


def _emit(persist, **kwargs) -> None:
    if persist is not None:
        persist.insert_act(**kwargs)
    else:
        _buffer_act(**kwargs)


def _norm_host(h: str) -> str:
    return h.strip().lower().rstrip(".")


# --- rules --------------------------------------------------------------
class Rule:
    """One authorized entry: host OR cidr, plus a required port set."""

    __slots__ = ("host", "cidr", "ports")

    def __init__(self, host: str | None, cidr: str | None, ports: list[int]):
        self.host = _norm_host(host) if host else None
        self.cidr = ipaddress.ip_network(cidr, strict=False) if cidr else None
        self.ports = frozenset(ports)

    def matches_host(self, host: str) -> bool:
        if self.host is None:
            return False
        h = _norm_host(host)
        return h == self.host or h.endswith("." + self.host)

    def matches_ip(self, ip: str) -> bool:
        if self.cidr is None:
            return False
        try:
            return ipaddress.ip_address(ip) in self.cidr
        except ValueError:
            return False

    def matches_port(self, port: int | None) -> bool:
        return port is not None and port in self.ports

    def __repr__(self) -> str:
        kind = f"host={self.host}" if self.host else f"cidr={self.cidr}"
        return f"Rule({kind}, ports={sorted(self.ports)})"


def _coerce_ports(ports: Any) -> list[int] | None:
    if not isinstance(ports, list) or not ports:
        return None
    out: list[int] = []
    for p in ports:
        if not isinstance(p, int):
            try:
                p = int(p)
            except (TypeError, ValueError):
                return None
        if not (1 <= p <= 65535):
            return None
        out.append(p)
    return out


def _parse_rules(data: dict, persist=None) -> list[Rule]:
    entries = data.get("authorized")
    if entries is None:
        return []  # shipped default has authorized: []
    if not isinstance(entries, list):
        _emit(persist, stage=0, act_type="REFUSE", entry="scope", status="done",
              evidence={"reason": "authorized-not-list", "fallback": "empty"})
        return []

    rules: list[Rule] = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            _emit(persist, stage=0, act_type="DEFAULT-REPAIRED", entry="scope",
                  status="done", evidence={"reason": "entry-not-mapping", "index": i})
            continue
        host = entry.get("host")
        cidr = entry.get("cidr")
        if bool(host) == bool(cidr):
            _emit(persist, stage=0, act_type="DEFAULT-REPAIRED", entry="scope",
                  status="done",
                  evidence={"reason": "entry-needs-exactly-one-of-host-cidr",
                            "index": i})
            continue
        ports = _coerce_ports(entry.get("ports"))
        if ports is None:
            _emit(persist, stage=0, act_type="DEFAULT-REPAIRED", entry="scope",
                  status="done",
                  evidence={"reason": "entry-invalid-ports", "index": i})
            continue
        try:
            rules.append(Rule(host=host, cidr=cidr, ports=ports))
        except Exception as e:  # bad CIDR etc.
            _emit(persist, stage=0, act_type="DEFAULT-REPAIRED", entry="scope",
                  status="done",
                  evidence={"reason": "entry-invalid", "index": i,
                            "error": type(e).__name__})
            continue
    return rules


def _load_rules(path: Path, persist=None) -> list[Rule]:
    if not path.exists():
        _emit(persist, stage=0, act_type="REFUSE", entry="scope", status="done",
              evidence={"reason": "missing", "fallback": "empty"})
        return []
    if yaml is None:
        _emit(persist, stage=0, act_type="REFUSE", entry="scope", status="done",
              evidence={"reason": "pyyaml-missing", "fallback": "empty"})
        return []
    try:
        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception as e:
        _emit(persist, stage=0, act_type="REFUSE", entry="scope", status="done",
              evidence={"reason": "unreadable", "error": type(e).__name__,
                        "fallback": "empty"})
        return []
    if not isinstance(data, dict):
        _emit(persist, stage=0, act_type="REFUSE", entry="scope", status="done",
              evidence={"reason": "not-a-mapping", "fallback": "empty"})
        return []
    return _parse_rules(data, persist)


# --- Scope class --------------------------------------------------------
class Scope:
    """Two-boundary scope gate. Holds an optional persist for REFUSE acts."""

    def __init__(self, rules: list[Rule], persist=None):
        self._rules = rules
        self._empty = not rules
        self._persist = persist

    @property
    def is_empty(self) -> bool:
        return self._empty

    @property
    def rule_count(self) -> int:
        return len(self._rules)

    # -- boundary 1: stage entry ----------------------------------------
    '''def check(self, host: str, port: int, *, context: str = "stage") -> tuple[bool, str]:
        """Literal host + port match. Called at stage entry."""
        if self._empty:
            self._refuse(host=host, port=port, context=context, reason="empty-scope")
            return False, "empty-scope"
        for r in self._rules:
            if r.matches_host(host) and r.matches_port(port):
                return True, "ok"
        self._refuse(host=host, port=port, context=context, reason="host-or-port-not-in-scope")
        return False, "host-or-port-not-in-scope" '''

    def check(self, host: str, port: int, *, context: str = "stage") -> tuple[bool, str]:
        """Literal host + port match. Called at stage entry.

        CIDR-only rules cannot be verified without DNS (network activity), so
        this method defers them to check_resolved (client boundary). A CIDR
        rule whose port matches passes here; the IP check happens at the
        client layer before the HTTP request.
        """
        
        if self._empty:
            self._refuse(host=host, port=port, context=context, reason="empty-scope")
            return False, "empty-scope"
        for r in self._rules:
            if not r.matches_port(port):
                continue
            if r.matches_host(host):
                return True, "ok"
            if r.cidr is not None:
                # Defer to client boundary; do not refuse yet.
                return True, "ok-cidr-deferred"
        self._refuse(host=host, port=port, context=context,
                     reason="host-or-port-not-in-scope")
        return False, "host-or-port-not-in-scope"
    
    # -- boundary 2: client layer ---------------------------------------
    def check_resolved(
        self, host: str, ip: str, port: int, *, context: str = "client"
    ) -> tuple[bool, str]:
        """Resolved IP + hostname re-check. Called by net/client.py."""
        if self._empty:
            self._refuse(host=host, port=port, ip=ip, context=context,
                         reason="empty-scope")
            return False, "empty-scope"
        for r in self._rules:
            origin_ok = r.matches_host(host) or r.matches_ip(ip)
            if origin_ok and r.matches_port(port):
                return True, "ok"
        self._refuse(host=host, port=port, ip=ip, context=context,
                     reason="ip-or-port-not-in-scope")
        return False, "ip-or-port-not-in-scope"

    # -- redirects ------------------------------------------------------
    def check_url(self, url: str, *, context: str = "redirect") -> tuple[bool, str]:
        """Parse and re-check a redirect target. Never follow without this."""
        try:
            parsed = urlparse(url)
        except Exception:
            self._refuse(host=url, port=None, context=context, reason="url-parse-error")
            return False, "url-parse-error"
        host = parsed.hostname
        if not host:
            self._refuse(host=url, port=None, context=context, reason="url-no-host")
            return False, "url-no-host"
        try:
            port = parsed.port
        except ValueError:
            self._refuse(host=host, port=None, context=context, reason="url-invalid-port")
            return False, "url-invalid-port"
        if port is None:
            port = 443 if parsed.scheme == "https" else 80
        return self.check(host, port, context=context)

    # -- refusal --------------------------------------------------------
    def _refuse(self, *, host, port, reason, context, ip=None) -> None:
        _emit(self._persist, stage=0, act_type="REFUSE", entry=str(host),
              status="done",
              evidence={"reason": reason, "host": host, "port": port,
                        "ip": ip, "context": context})


# --- load ---------------------------------------------------------------
def load(cfg: dict, persist=None) -> Scope:
    path = Path(cfg.get("scope_file", "defaults/scope.yaml"))
    rules = _load_rules(path, persist)
    return Scope(rules, persist=persist)