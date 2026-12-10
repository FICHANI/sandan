"""sandan/core — persistence, boot sequencing, state, loop, budget, coverage.

Public-surface re-exports only. Each submodule owns its concern (spec §3).
Nothing here implements logic or writes storage.

Boot path (build step 1):
    from sandan import config
    from sandan.core import boot
    cfg = config.load_config()
    persist, report = boot(cfg)          # zero network

Loop path (build step 3):
    from sandan.core import State, Loop
    state = State.from_persist(persist)
    loop  = Loop(cfg, persist, state)
    loop.run_cycle()

`load` is NOT re-exported — it does not exist in this package. `boot` is
unique to resume.py. `Persist`, `State`, `Loop`, `BootReport` are unique to
their owners.
"""

from __future__ import annotations

from sandan.core import loop, persist, resume, state
from sandan.core.loop import CYCLE, Loop, LoopError
from sandan.core.persist import Persist
from sandan.core.resume import BootReport, boot
from sandan.core.state import MAX_STAGE, State, StateError

__all__ = [
    # submodules
    "loop",
    "persist",
    "resume",
    "state",
    # unique public names
    "CYCLE",
    "Loop",
    "LoopError",
    "Persist",
    "BootReport",
    "boot",
    "MAX_STAGE",
    "State",
    "StateError",
]