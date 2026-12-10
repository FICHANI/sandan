"""
Owner: core/state.py. Axioms: A16 (state derived from DB, never the reverse).

Holds the live state the loop and stages read. Every write that must survive a
crash goes through persist. Fields carry a durability tier so callers
cannot accidentally claim a durable write that only existed in memory:

  durable  — backed by a DB row (acts, spend). Source of truth.
  snapshot — derived; in the JSON snapshot; rebuildable.
  memory   — lost on restart; recomputed at boot.

Stages reach persist ONLY through this module. They call
record_act / record_response / spend / set_stage and never import persist.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sandan.speak.acts import ActType, emit as emit_act


MAX_STAGE = 5


class Durability:
    DURABLE = "durable"
    SNAPSHOT = "snapshot"
    MEMORY = "memory"


# Which tier each field belongs to. Anything not listed defaults to memory.
_FIELD_TIERS: dict[str, str] = {
    "stage": Durability.DURABLE,
    "entry": Durability.DURABLE,
    "budget_balance": Durability.DURABLE,
    "budget_total": Durability.SNAPSHOT,
    "degraded": Durability.SNAPSHOT,
    "paused": Durability.MEMORY,
    "stopped": Durability.MEMORY,
}


class StateError(Exception):
    """Invalid transition or exhausted budget."""


@dataclass
class State:
    persist: Any                       # duck-typed; core/persist.Persist
    stage: int = 0
    entry: str | None = None
    budget_total: float = 1000.0       # ASSUMPTION: spec has no budget size
    budget_balance: float = 1000.0
    paused: bool = False
    stopped: bool = False
    degraded: dict[str, str] = field(default_factory=dict)

    # -- construction ----------------------------------------------------
    @classmethod
    def from_persist(cls, persist, budget_total: float = 1000.0) -> "State":
        st = cls(persist=persist, budget_total=float(budget_total),
                 budget_balance=float(budget_total))
        # Seed budget balance from the spend ledger if any rows exist.
        try:
            row = persist.conn.execute(
                "SELECT balance FROM spend ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                st.budget_balance = float(row["balance"])
        except Exception:
            pass
        return st

    # -- durability ------------------------------------------------------
    def durability_of(self, field_name: str) -> str:
        return _FIELD_TIERS.get(field_name, Durability.MEMORY)

    def durable(self, field_name: str) -> bool:
        return self.durability_of(field_name) == Durability.DURABLE

    # -- degraded flags --------------------------------------------------
    def is_degraded(self) -> bool:
        return bool(self.degraded)

    def degrade(self, subsystem: str, reason: str) -> None:
        if self.degraded.get(subsystem) == reason:
            return
        self.degraded[subsystem] = reason
        self.record_act(
            ActType.DEGRADED, entry=subsystem,
            evidence={"reason": reason, "stage": self.stage},
        )

    def clear_degraded(self, subsystem: str) -> None:
        self.degraded.pop(subsystem, None)

    # -- stage / entry ---------------------------------------------------
    def set_stage(self, stage: int) -> None:
        if not isinstance(stage, int) or not (0 <= stage <= MAX_STAGE):
            raise StateError(f"stage must be 0..{MAX_STAGE}, got {stage!r}")
        self.stage = stage

    def set_entry(self, entry: str | None) -> None:
        self.entry = entry

    # -- pause / stop (spec §5.4) ---------------------------------------
    def pause(self) -> None:
        if self.stopped or self.paused:
            return
        self.paused = True
        self.record_act(ActType.PAUSED, entry=self.entry,
                        evidence={"reason": "operator-request"})

    def resume(self) -> None:
        if self.stopped or not self.paused:
            return
        self.paused = False
        self.record_act(ActType.RESUMED, entry=self.entry,
                        evidence={"reason": "operator-request"})

    def stop(self) -> None:
        if self.stopped:
            return
        self.stopped = True
        self.paused = False
        self.record_act(ActType.STOPPED, entry=self.entry,
                        evidence={"reason": "operator-request"})

    def should_run(self) -> bool:
        return not (self.stopped or self.paused)

    # -- budget (A7) -----------------------------------------------------
    def check_budget(self, cost: float) -> bool:
        return self.budget_balance >= float(cost)

    def spend(self, cost: float, action: str) -> float:
        cost = float(cost)
        if cost < 0:
            raise StateError(f"cost must be >= 0, got {cost!r}")
        if not self.check_budget(cost):
            raise StateError(
                f"budget exhausted: balance={self.budget_balance}, cost={cost}"
            )
        new_balance = self.persist.spend(action, cost)
        if new_balance is None:
            # persist is degraded; do not claim a durable write
            self.degrade("persist", "spend-write-failed")
        else:
            self.budget_balance = float(new_balance)
        return self.budget_balance

    # -- persistence proxies (stages call THESE; only state calls persist)
    def record_act(self, act_type, *, entry=None, evidence=None,
                   stage=None, status="done"):
        return emit_act(
            self.persist, act_type,
            entry=entry if entry is not None else self.entry,
            evidence=evidence,
            stage=stage if stage is not None else self.stage,
            status=status,
        )

    def record_response(self, request_act_id, *, act_type, entry,
                        status="done", evidence=None,
                        request_status="done", cards=None):
        return self.persist.record_response(
            request_act_id,
            stage=self.stage,
            act_type=act_type if isinstance(act_type, str) else act_type.value,
            entry=entry,
            status=status,
            evidence=evidence,
            request_status=request_status,
            cards=cards,
        )

    # -- checkpoint / snapshot ------------------------------------------
    def checkpoint(self):
        return self.persist.checkpoint(self.snapshot())

    def snapshot(self) -> dict:
        return {
            "stage": self.stage,
            "entry": self.entry,
            "budget_total": self.budget_total,
            "budget_balance": self.budget_balance,
            "degraded": dict(self.degraded),
        }

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "entry": self.entry,
            "budget_total": self.budget_total,
            "budget_balance": self.budget_balance,
            "paused": self.paused,
            "stopped": self.stopped,
            "degraded": dict(self.degraded),
        }

    def restore(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        try:
            v = int(data.get("stage", self.stage))
            if 0 <= v <= MAX_STAGE:
                self.stage = v
        except (TypeError, ValueError):
            pass
        entry = data.get("entry")
        if entry is None or isinstance(entry, str):
            self.entry = entry
        try:
            self.budget_total = float(data.get("budget_total", self.budget_total))
            self.budget_balance = float(data.get("budget_balance", self.budget_balance))
        except (TypeError, ValueError):
            pass
        deg = data.get("degraded")
        if isinstance(deg, dict):
            self.degraded = {str(k): str(v) for k, v in deg.items()}