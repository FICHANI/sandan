"""tests/test_snapshot.py — every snapshot failure mode emits its check."""
from __future__ import annotations

import json

import pytest


def _write(persist, mutate):
    assert persist.snapshot() is True
    snap = json.loads(persist.snapshot_path.read_text())
    mutate(snap)
    persist.snapshot_path.write_text(json.dumps(snap))


def test_absent(persist):
    ok, reason = persist.verify_snapshot()
    assert not ok and reason == "absent"


def test_truncated_file(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    persist.snapshot()
    persist.snapshot_path.write_text("{invalid json")
    ok, reason = persist.verify_snapshot()
    assert not ok and "unreadable" in reason


def test_hash_mismatch(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    _write(persist, lambda s: s.update({"payload_sha256": "0" * 64}))
    ok, reason = persist.verify_snapshot()
    assert not ok and "payload_sha256" in reason


def test_schema_version_mismatch(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    _write(persist, lambda s: s.update({"schema_version": 999}))
    ok, reason = persist.verify_snapshot()
    assert not ok and "schema_version" in reason


def test_missing_key(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    _write(persist, lambda s: s.pop("row_counts", None))
    ok, reason = persist.verify_snapshot()
    assert not ok and "missing-key" in reason


def test_last_act_ahead_of_db(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    _write(persist, lambda s: s.update({"last_act_id": 99999}))
    ok, reason = persist.verify_snapshot()
    assert not ok and "last_act_id" in reason


def test_valid_snapshot_passes(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    persist.snapshot()
    ok, reason = persist.verify_snapshot()
    assert ok and reason == "ok"