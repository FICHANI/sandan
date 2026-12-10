"""sandan/security — package.

Public-surface re-exports only. Each submodule is the sole owner of its concern;
 nothing here implements logic, loads files, or writes storage. 
Boot sequencing belongs to core/resume.py; per-request checks belong to the call
 sites (term/ws.py, api/routes.py, net/client.py).

Usage:
    from sandan.security import auth, scope

    authenticator = auth.load(cfg, persist)   # token + origin gate
    gate          = scope.load(cfg, persist)  # two-boundary scope gate

Names re-exported below are unambiguous across submodules. `load()` and
`drain_pending_acts()` exist in BOTH submodules — each owns its own repair
buffer, matching the config.py pattern. They are
intentionally NOT re-exported here so a caller can never accidentally import
one and mean the other. Always call them via the submodule.
"""

from __future__ import annotations

from sandan.security import auth, scope
from sandan.security.auth import Auth, AuthBootError
from sandan.security.scope import Rule, Scope

__all__ = [
    # submodules (call load() / drain_pending_acts() through these)
    "auth",
    "scope",
    # unambiguous types and errors
    "Auth",
    "AuthBootError",
    "Rule",
    "Scope",
]