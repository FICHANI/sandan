"""
Owner: core/resume.py. Called by: main.py only. Axioms: A16.

Actual in-memory state application is owned by core/state.py.
This module validates, verifies, replays, marks interrupted, flushes repairs, and emits the BOOT act.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from sandan import config as config_mod
from sandan.core.persist import Persist


@dataclass
class BootReport:
    ok: bool = True
    snapshot: str = "absent"
    replayed: int = 0
    interrupted_marked: int = 0
    repaired: int = 0
    rejections: list[str] = field(default_factory=list)
    degraded: bool = False
    notes: list[str] = field(default_factory=list)


def _data_dir(cfg: dict) -> Path:
    return Path(cfg.get("token_file", "data/token")).parent


def _snapshot_last_id(persist: Persist) -> int:
    try:
        with persist.snapshot_path.open("r", encoding="utf-8") as f:
            return int(json.load(f).get("last_act_id", 0))
    except Exception:
        return 0


def _validate_defaults(cfg: dict, persist: Persist, report: BootReport) -> None:
    """Light boot gates. Deep validators belong to each file's owner."""
    # scope: missing/malformed -> empty scope (nothing runs), repair act.
    scope_path = Path(cfg.get("scope_file", "defaults/scope.yaml"))
    scope_ok = True
    if not scope_path.exists():
        scope_ok = False
        reason = "missing"
    else:
        try:
            import yaml  # local import keeps boot resilient if PyYAML is broken
            with scope_path.open("r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if not isinstance(data, dict) or "authorized" not in data:
                scope_ok = False
                reason = "invalid"
        except Exception:
            scope_ok = False
            reason = "unreadable"
    if not scope_ok:
        persist.insert_act(stage=0, act_type="DEFAULT-REPAIRED", entry="scope",
                           status="done", evidence={"reason": reason, "fallback": "empty"})
        report.repaired += 1
        report.notes.append(f"scope:{reason}->empty")

    # axioms: A1-A16 must all be present (A9/A15 reserved is valid).
    axioms_path = Path("defaults/axioms.txt")
    ids: set[str] = set()
    if axioms_path.exists():
        try:
            for line in axioms_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = [p.strip() for p in line.split("|")]
                if parts and parts[0].startswith("A"):
                    ids.add(parts[0])
        except Exception:
            pass
    missing = {f"A{i}" for i in range(1, 17)} - ids
    if missing:
        persist.insert_act(stage=0, act_type="DEFAULT-REPAIRED", entry="axioms",
                           status="done",
                           evidence={"reason": "missing-ids", "ids": sorted(missing)})
        report.repaired += 1
        report.notes.append(f"axioms:missing:{sorted(missing)}")


def boot(cfg: dict) -> tuple[Persist | None, BootReport]:
    """Boot sequence: open DB -> validate defaults -> verify snapshot ->
    replay -> mark interrupted -> flush repairs -> BOOT act. Zero network."""
    report = BootReport()
    data = _data_dir(cfg)
    db_path = data / "sandan.db"
    log_path = data / "logs" / "acts.log"
    snapshot_path = data / "sandan.snapshot.json"
    bootstrap = Path("defaults/bootstrap.db")

    # 1. Open DB (creates schema if missing; copies bootstrap.db if present).
    try:
        persist = Persist.open(db_path, log_path, snapshot_path, bootstrap_path=bootstrap)
    except Exception as e:  # noqa: BLE001
        report.ok = False
        report.rejections.append(f"persist-open:{type(e).__name__}:{e}")
        return None, report

    # 2. Validate defaults (emits DEFAULT-REPAIRED acts).
    _validate_defaults(cfg, persist, report)

    # 3. Snapshot verification.
    ok, reason = persist.verify_snapshot()
    report.snapshot = "ok" if ok else reason
    if ok:
        last_id = _snapshot_last_id(persist)
    else:
        last_id = 0
        if reason != "absent":
            persist.insert_act(stage=0, act_type="REJECT", entry="snapshot",
                               status="done", evidence={"check": reason})
            report.rejections.append(f"snapshot:{reason}")
        # snapshot fails -> replay acts over defaults, else rebuild.
        if persist.get_max_act_id() == 0:
            rebuilt = persist.rebuild_from_log()
            report.notes.append(f"rebuilt_from_log:{rebuilt}")

    # 4. Replay DB acts with id > last_id (closes the snapshot lag).
    report.replayed = len(persist.replay_db_since(last_id))

    # 5. Mark interrupted pending requests (never retried silently).
    report.interrupted_marked = persist.mark_interrupted()

    # 6. Flush config repair events buffered before persist was open.
    for act in config_mod.drain_pending_acts():
        persist.insert_act(
            stage=act.get("stage", 0),
            act_type=act["act_type"],
            entry=act.get("entry"),
            status=act.get("status", "done"),
            evidence=act.get("evidence"),
        )
        report.repaired += 1

    # 7. BOOT act — every start leaves evidence.
    persist.insert_act(
        stage=0, act_type="BOOT", entry="boot", status="done",
        evidence={"snapshot": report.snapshot, "replayed": report.replayed,
                  "interrupted": report.interrupted_marked,
                  "repaired": report.repaired},
    )

    report.degraded = persist.degraded
    return persist, report