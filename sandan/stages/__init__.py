"""sandan/stages — five stage handlers, one per file. Each emits ≥1 card.

Public-surface re-exports only. Each submodule is a sole owner.

Handler contract (consumed by core/loop.Loop.register):
    make_handler(cfg, persist, state, **stage_kwargs) -> Callable[[], dict]

    The returned callable is invoked by the loop with no arguments and
    returns a dict:
        {"cards": [<card>, ...],
         "blocked": bool,         # True if dependent stages must not run
         "summary": <str>}        # operator-visible one-liner
"""

from __future__ import annotations

from sandan.stages import s1_read, s2_confess, s3_gate, s4_field, s5_negative

__all__ = ["s1_read", "s2_confess", "s3_gate", "s4_field", "s5_negative"]

