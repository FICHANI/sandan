"""tests/test_persist_resume.py — resume reconstructs state from DB and snapshot."""

from __future__ import annotations

import json

import pytest

from tests.conftest import make_bulletproof_defaults


def test_max_act_id_increments(persist):
    a = persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    b = persist.insert_act(stage=0, act_type="BOOT", entry="y", status="done")
    assert b > a
    assert persist.get_max_act_id() == b


def test_snapshot_roundtrip(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    persist.insert_act(stage=0, act_type="BOOT", entry="y", status="done")
    assert persist.snapshot() is True
    ok, reason = persist.verify_snapshot()
    assert ok and reason == "ok"


def test_replay_since_last_act(persist):
    ids = []
    for i in range(3):
        ids.append(persist.insert_act(stage=0, act_type="BOOT",
                                      entry=f"x{i}", status="done"))
    persist.snapshot()
    snap = json.loads(persist.snapshot_path.read_text())
    assert snap["last_act_id"] == ids[-1]

    new_id = persist.insert_act(stage=0, act_type="CLAIM", entry="new", status="done")
    records = persist.replay_db_since(ids[-1])
    assert len(records) == 1
    assert records[0]["id"] == new_id
    assert records[0]["entry"] == "new"


def test_checkpoint_roundtrip(persist):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    state = {"stage": 2, "entry": "target:8080"}
    persist.checkpoint(state)
    row = persist.conn.execute(
        "SELECT state_json FROM checkpoint ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert json.loads(row["state_json"]) == state


def test_reopen_keeps_acts(persist, data_dir):
    persist.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    count_before = persist.get_max_act_id()
    persist.close()

    from sandan.core.persist import Persist
    p2 = Persist.open(
        data_dir / "sandan.db",
        data_dir / "logs" / "acts.log",
        data_dir / "sandan.snapshot.json",
        bootstrap_path=None,
    )
    try:
        assert p2.get_max_act_id() == count_before
    finally:
        p2.close()


def test_resume_replays_after_snapshot(tmp_path, monkeypatch):
    """Acts written *after* the snapshot must be replayed on next boot."""
    from sandan.core.persist import Persist
    from sandan.core import resume
    make_bulletproof_defaults(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.chdir(tmp_path)

    p = Persist.open(
        data / "sandan.db", data / "logs" / "acts.log",
        data / "sandan.snapshot.json", bootstrap_path=None,
    )
    p.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    p.snapshot()                    # snapshot boundary: last_act_id = 1
    p.insert_act(stage=0, act_type="CLAIM", entry="post-snapshot",
                 status="done")     # this act is NOT in the snapshot
    p.close()

    cfg = {
        "token_file": str(data / "token"),
        "scope_file": str(tmp_path / "defaults" / "scope.yaml"),
    }
    persist, report = resume.boot(cfg)
    assert persist is not None
    try:
        assert report.replayed >= 1     # the post-snapshot CLAIM
        rows = persist.conn.execute(
            "SELECT act_type FROM acts WHERE act_type='CLAIM'"
        ).fetchall()
        assert len(rows) >= 1
    finally:
        persist.close()


def test_resume_rejects_bad_snapshot(tmp_path, monkeypatch):
    from sandan.core.persist import Persist
    from sandan.core import resume
    make_bulletproof_defaults(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.chdir(tmp_path)

    p = Persist.open(
        data / "sandan.db", data / "logs" / "acts.log",
        data / "sandan.snapshot.json", bootstrap_path=None,
    )
    p.insert_act(stage=0, act_type="BOOT", entry="x", status="done")
    p.snapshot()
    # Corrupt: schema_version
    snap = json.loads(p.snapshot_path.read_text())
    snap["schema_version"] = 999
    p.snapshot_path.write_text(json.dumps(snap))
    p.close()

    cfg = {
        "token_file": str(data / "token"),
        "scope_file": str(tmp_path / "defaults" / "scope.yaml"),
    }
    persist, report = resume.boot(cfg)
    assert persist is not None
    try:
        rejects = persist.conn.execute(
            "SELECT evidence_json FROM acts WHERE act_type='REJECT'"
        ).fetchall()
        assert len(rejects) >= 1
        assert any("schema_version" in (r["evidence_json"] or "") for r in rejects)
    finally:
        persist.close()