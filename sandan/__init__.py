"""SANDAN — Technical Project Documentation scaffold.

Persistent / fallback-first / defaults ship working. One owner per concern.
Every action accounted for. Every stage leaves evidence.

This module intentionally imports nothing. Submodules are peers (ownership rule);
 importing one must never trigger another's load-time side effects (config read, DB open, token creation).
Callers import what they need:

    from sandan import config
    from sandan.core import boot
    from sandan.security import auth, scope

Version mirrors the spec document version, not an independent release number.
"""
from __future__ import annotations

__version__ = "3.2"
__all__: list[str] = []