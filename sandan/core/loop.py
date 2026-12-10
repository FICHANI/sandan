"""
Owner: core/loop.py. Axioms: A1, A2, A12, A13, A14, A16.

Phase order is fixed by spec §3 and asserted by tests/test_loop.py via CYCLE.
Pause/stop are honoured at every phase boundary. A12 is enforced by emitting a 
HANDOFF act at each phase transition, so a full cycle always contains at least 
one speech act. If a cycle runs zero phases (already paused or stopped) and 
state has already announced PAUSED/STOPPED, no CONCEDE is emitted to avoid d
ouble-speech.

A10 boundary: the loop only sequences the six fixed phases. It does not choose
arbitrary actions. Stage handlers are responsible for staying inside the fixed
command set and for routing every network action through state → persist WAL.
This module never opens a socket.
"""

from __future__ import annotations

from typing import Any, Callable

from sandan.speak.acts import ActType, emit as emit_act


CYCLE: tuple[str, ...] = ("INDEX", "READ", "CONFESS", "VERDICT", "SPEAK", "BAIT")


class LoopError(Exception):
    """Invalid loop configuration (unknown phase registered, etc.)."""


class Loop:
    """Fixed-order cycle driver. Handlers are plugged in by stages/*.py."""

    def __init__(self, cfg, persist, state):
        self.cfg = cfg
        self.persist = persist
        self.state = state
        self._handlers: dict[str, Callable[[], Any]] = {}

    # -- registration ----------------------------------------------------
    def register(self, phase: str, handler: Callable[[], Any]) -> None:
        if phase not in CYCLE:
            raise LoopError(
                f"unknown phase {phase!r}; allowed: {CYCLE}"
            )
        self._handlers[phase] = handler

    def unregister(self, phase: str) -> None:
        self._handlers.pop(phase, None)

    @property
    def registered_phases(self) -> tuple[str, ...]:
        return tuple(p for p in CYCLE if p in self._handlers)

    # -- pause / stop ---------------------------------------
    def request_pause(self) -> None:
        self.state.pause()

    def request_resume(self) -> None:
        self.state.resume()

    def request_stop(self) -> None:
        self.state.stop()
        self.state.checkpoint()

    # -- cycle -----------------------------------------------------------
    def run_cycle(self) -> dict:
        """Run one cycle. Returns a report. Never raises for handler errors."""
        report: dict[str, Any] = {
            "phases": [],
            "skipped": [],
            "errors": [],
            "paused": False,
            "stopped": False,
        }

        prev_phase = "(start)"
        for phase in CYCLE:
            if self.state.stopped:
                report["stopped"] = True
                break
            if self.state.paused:
                report["paused"] = True
                break

            # A12: speak before acting. One HANDOFF per phase transition.
            emit_act(
                self.persist, ActType.HANDOFF,
                entry=self.state.entry,
                stage=self.state.stage,
                evidence={
                    "from": prev_phase,
                    "to": phase,
                    "reason": "cycle-transition",
                    "stage": self.state.stage,
                },
            )
            prev_phase = phase

            handler = self._handlers.get(phase)
            if handler is None:
                report["skipped"].append(phase)
                continue

            try:
                handler()
            except Exception as e:  # noqa: BLE001 - handlers must not kill loop
                report["errors"].append({
                    "phase": phase,
                    "error": type(e).__name__,
                    "message": str(e),
                })
                # A handler failure is a degraded condition, not a stop.
                self.state.degrade(f"phase:{phase}", type(e).__name__)
            report["phases"].append(phase)

        # A12 defensive: if we ran nothing AND the state has not already
        # spoken (no PAUSED/STOPPED act was emitted this call), concede.
        if not report["phases"] and not (report["paused"] or report["stopped"]):
            emit_act(
                self.persist, ActType.CONCEDE,
                entry=self.state.entry,
                stage=self.state.stage,
                evidence={"reason": "no-phases-ran"},
            )

        return report

    def run_forever(self, max_cycles: int | None = None) -> None:
        """Convenience loop for the operator CLI. Tests use max_cycles."""
        n = 0
        while not self.state.stopped:
            if self.state.paused:
                break
            self.run_cycle()
            n += 1
            if max_cycles is not None and n >= max_cycles:
                break