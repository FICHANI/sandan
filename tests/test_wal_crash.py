"""tests/test_wal_crash.py — interrupted requests, log replay, corrupt lines.

Actual `kill -9` cannot be simulated deterministically in-process. These tests
assert the *outcome* the WAL protocol guarantees:
  - a pending request is marked interrupted on next boot
  - interrupted requests are never retried silently
  - the acts.log can rebuild the acts table if the DB is missing
  - malformed log lines are skipped; valid lines survive
"""
from __future__ import annotations

import os

import pytest


def test_pending_becomes_interrupted(persist):
    act_id = persist.insert_act(stage=2, act_type="REQUEST",
                                 entry="http://x:80/", status="pending")
    count = persist.mark_interrupted()
    assert count == 1
    row = persist.conn.execute(
        "SELECT status FROM acts WHERE id=?", (act_id,)
    ).fetchone()
    assert row["status"] == "interrupted"


def test_interrupted_idempotent(persist):
    persist.insert_act(stage=2, act_type="REQUEST", entry="x", status="pending")
    assert persist.mark_interrupted() == 1
    assert persist.mark_interrupted() == 0


def test_no_pending_left_after_mark(persist):
    persist.insert_act(stage=2, act_type="REQUEST", entry="a", status="pending")
    persist.insert_act(stage=2, act_type="REQUEST", entry="b", status="pending")
    persist.mark_interrupted()
    row = persist.conn.execute(
        "SELECT COUNT(*) AS n FROM acts WHERE status='pending'"
    ).fetchone()
    assert row["n"] == 0


def test_done_acts_not_touched(persist):
    act_id = persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    persist.mark_interrupted()
    row = persist.conn.execute(
        "SELECT status FROM acts WHERE id=?", (act_id,)
    ).fetchone()
    assert row["status"] == "done"


def test_log_rebuild_after_db_loss(persist):
    for i in range(3):
        persist.insert_act(stage=0, act_type="BOOT",
                           entry=f"x{i}", status="done")
    assert persist.get_max_act_id() == 3
    persist.close()

    os.remove(persist.db_path)

    from sandan.core.persist import Persist
    p2 = Persist.open(
        persist.db_path, persist.log_path, persist.snapshot_path,
        bootstrap_path=None,
    )
    try:
        assert p2.get_max_act_id() == 0
        rebuilt = p2.rebuild_from_log()
        assert rebuilt == 3
        assert p2.get_max_act_id() == 3
    finally:
        p2.close()


def test_corrupt_log_lines_skipped(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    # Append garbage + a minimal valid record
    with persist.log_path.open("a", encoding="utf-8") as f:
        f.write("not json at all\n")
        f.write("{}\n")  # missing required keys
        f.write('{"act_type": "CLAIM", "status": "done", '
                '"entry": "y", "stage": 0, "id": 2, "ts": "now", '
                '"evidence": null, "request_id": null}\n')
    persist.close()
    os.remove(persist.db_path)

    from sandan.core.persist import Persist
    p2 = Persist.open(
        persist.db_path, persist.log_path, persist.snapshot_path,
        bootstrap_path=None,
    )
    try:
        rebuilt = p2.rebuild_from_log()
        assert rebuilt == 2   # BOOT + CLAIM, garbage and {} skipped
    finally:
        p2.close()


def test_rebuild_does_not_duplicate(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    persist.close()
    # Reopen without deleting the DB; rebuild should be a no-op
    from sandan.core.persist import Persist
    p2 = Persist.open(
        persist.db_path, persist.log_path, persist.snapshot_path,
        bootstrap_path=None,
    )
    try:
        assert p2.get_max_act_id() == 1
        inserted = p2.rebuild_from_log()
        assert inserted == 0  # INSERT OR IGNORE
        assert p2.get_max_act_id() == 1
    finally:
        p2.close()