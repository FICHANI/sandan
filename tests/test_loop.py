"""tests/test_loop.py — cycle order INDEX→READ→CONFESS→VERDICT→SPEAK→BAIT."""
from __future__ import annotations

import pytest

from tests.conftest import MockPersist, MockState


def test_cycle_order_is_fixed():
    from sandan.core.loop import CYCLE
    assert CYCLE == ("INDEX", "READ", "CONFESS", "VERDICT", "SPEAK", "BAIT")


def test_cycle_runs_all_phases():
    from sandan.core.loop import Loop, CYCLE
    state, persist = MockState(), MockPersist()
    loop = Loop({}, persist, state)
    calls: list[str] = []
    for phase in CYCLE:
        loop.register(phase, lambda p=phase: calls.append(p))
    report = loop.run_cycle()
    assert tuple(calls) == CYCLE
    assert report["phases"] == list(CYCLE)
    assert report["skipped"] == []
    assert report["errors"] == []


def test_unregistered_phases_are_skipped():
    from sandan.core.loop import Loop
    state, persist = MockState(), MockPersist()
    loop = Loop({}, persist, state)
    loop.register("INDEX", lambda: None)
    report = loop.run_cycle()
    assert report["phases"] == ["INDEX"]
    assert report["skipped"] == ["READ", "CONFESS", "VERDICT", "SPEAK", "BAIT"]


def test_handler_error_does_not_abort_cycle():
    from sandan.core.loop import Loop
    state, persist = MockState(), MockPersist()
    loop = Loop({}, persist, state)
    def boom(): raise RuntimeError("boom")
    loop.register("INDEX", boom)
    loop.register("READ", lambda: None)
    report = loop.run_cycle()
    assert report["phases"] == ["INDEX", "READ"]
    assert len(report["errors"]) == 1
    assert report["errors"][0]["phase"] == "INDEX"
    assert "phase:INDEX" in state.degraded


def test_paused_cycle_runs_nothing():
    from sandan.core.loop import Loop
    state, persist = MockState(), MockPersist()
    state.paused = True
    loop = Loop({}, persist, state)
    loop.register("INDEX", lambda: None)
    report = loop.run_cycle()
    assert report["phases"] == []
    assert report["paused"] is True


def test_stopped_cycle_runs_nothing():
    from sandan.core.loop import Loop
    state, persist = MockState(), MockPersist()
    state.stopped = True
    loop = Loop({}, persist, state)
    loop.register("INDEX", lambda: None)
    report = loop.run_cycle()
    assert report["phases"] == []
    assert report["stopped"] is True


def test_unknown_phase_refused():
    from sandan.core.loop import Loop, LoopError
    state, persist = MockState(), MockPersist()
    loop = Loop({}, persist, state)
    with pytest.raises(LoopError):
        loop.register("GARBAGE", lambda: None)


def test_handoff_act_emitted_per_phase():
    from sandan.core.loop import Loop, CYCLE
    state, persist = MockState(), MockPersist()
    loop = Loop({}, persist, state)
    for phase in CYCLE:
        loop.register(phase, lambda: None)
    loop.run_cycle()
    handoffs = [a for a in persist.acts if a.get("act_type") == "HANDOFF"]
    assert len(handoffs) == len(CYCLE)
    # First handoff comes from "(start)" -> INDEX
    assert handoffs[0]["evidence"]["from"] == "(start)"
    assert handoffs[0]["evidence"]["to"] == "INDEX"