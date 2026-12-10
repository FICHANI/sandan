"""sandan/stages/s1_read.py — Stage 1: zero-attempt artifact pass.

Owner: stages/s1_read.py. Axioms: A1, A2 (but stage 1 does not touch the network),
A13, A14.

Zero network. No REQUEST/response acts — there is no network action to wrap
in WAL. Reads the input directory (fallback chain: explicit → input/ → cwd),
 lists artifacts, emits ONE aggregate card covering the pass.

Card shape (spec §5.5 aggregate pattern):
    entry       = the resolved directory (or "<blocked>" on failure)
    reachable   = True  (dir readable)
                  False (dir readable but artifact read failed — see evidence)
                  None  (dir partially readable)
    evidence    = {dir, source, count, truncated, artifacts: [...]}
    verdict     = "finding"      directory readable, ≥1 artifact listed
                  "stub"         directory readable, 0 artifacts
                  "missing"      directory missing / inaccessible (blocked)
    next        = {"action": "read <first artifact>" | "enter <host:port>",
                   "reason": "<axiom>"}

Act stream (for the terminal):
    INDEX  — directory opened, count + source
    CLAIM  — one per artifact (bounded to top 20 for stream sanity)
    REJECT — only when blocked; A14 requires evidence of the block

Blocked behaviour: returns {"blocked": True, ...}. Caller (loop or operator
command) is responsible for not running dependent stages. Stage 1 never
crashes on a missing input dir — it records the block honestly.
"""

from __future__ import annotations

from pathlib import Path

from sandan.index import artifacts as artifacts_mod
from sandan.index import cards as cards_mod
from sandan.speak.acts import ActType, emit as emit_act


STAGE = 1
MAX_ARTIFACTS_IN_CARD = 100
MAX_CLAIM_ACTS = 20


def run(cfg, persist, state, *, input_dir: str | Path | None = None,
        max_input_bytes: int | None = None) -> dict:
    """Run stage 1. Returns {cards, blocked, summary}."""
    root, source, blocked_reason = artifacts_mod.locate_input_dir(
        cfg, override=input_dir
    )

    if root is None:
        return _blocked(persist, state, blocked_reason,
                        check="locate-input-dir")

    try:
        listed = artifacts_mod.list_dir(root)
    except Exception as e:  # noqa: BLE001 — a listing failure is itself a block
        return _blocked(persist, state, f"list:{type(e).__name__}: {e}",
                        check="list-dir")

    limit = int(max_input_bytes or cfg.get("max_input_bytes", 65536))
    card = _build_card(root=root, source=source, listed=listed,
                       limit=limit)

    try:
        cards_mod.validate(card)
    except cards_mod.CardValidationError as e:
        return _blocked(persist, state, f"card-invalid:{e}",
                        check="card-validate")

    card_id = persist.insert_card(card)
    card["id"] = card_id

    # INDEX act for the directory pass
    emit_act(
        persist, ActType.INDEX,
        entry=str(root),
        stage=STAGE,
        evidence={
            "dir": str(root),
            "source": source,
            "count": len(listed),
            "truncated": len(listed) >= MAX_ARTIFACTS_IN_CARD,
        },
    )

    # CLAIM acts per artifact for visibility (bounded)
    for a in listed[:MAX_CLAIM_ACTS]:
        emit_act(
            persist, ActType.CLAIM,
            entry=a.path,
            stage=STAGE,
            evidence={
                "artifact": a.path,
                "size": a.size,
                "sha256": a.sha256,
                "expandable": a.expandable,
                "error": a.error,
            },
        )

    verdict = card["verdict"]
    return {
        "cards": [card],
        "blocked": False,
        "summary": (
            f"stage 1: {len(listed)} artifacts from {root} "
            f"(source={source}, verdict={verdict})"
        ),
    }


def make_handler(cfg, persist, state, *, input_dir: str | Path | None = None):
    """Return a no-arg handler for core/loop.Loop.register("INDEX", ...)."""
    def handler() -> dict:
        return run(cfg, persist, state, input_dir=input_dir)
    return handler


# ---------------------------------------------------------------------------
# internals
# ---------------------------------------------------------------------------
def _build_card(*, root: Path, source: str, listed: list, limit: int) -> dict:
    # Any listed artifact with a read error downgrades reachable to None.
    has_error = any(a.error for a in listed)
    reachable: bool | None
    if not listed:
        verdict = "stub"
        reachable = True
    elif has_error:
        verdict = "finding"      # at least one artifact was indexed
        reachable = None         # partial — some could not be hashed
    else:
        verdict = "finding"
        reachable = True

    artifacts_in_card = [
        {"name": a.path, "size": a.size,
         "sha256": a.sha256, "expandable": a.expandable,
         **({"error": a.error} if a.error else {})}
        for a in listed[:MAX_ARTIFACTS_IN_CARD]
    ]

    if listed:
        first = listed[0].path
        next_action = {"action": f"read {first}",
                       "reason": "A1: read the artifact before sending requests"}
    else:
        next_action = {"action": "enter <host:port>",
                       "reason": "A13: no artifacts to read; cover surface first"}

    return cards_mod.build(
        stage=STAGE,
        entry=str(root),
        link=None,
        action="LIST",
        reachable=reachable,
        verdict=verdict,
        evidence={
            "dir": str(root),
            "source": source,
            "count": len(listed),
            "truncated": len(listed) > MAX_ARTIFACTS_IN_CARD,
            "max_input_bytes": limit,
            "artifacts": artifacts_in_card,
        },
        next=next_action,
    )


def _blocked(persist, state, reason: str, *,
             check: str = "s1-blocked") -> dict:
    emit_act(
        persist, ActType.REJECT,
        entry="stage-1",
        stage=STAGE,
        evidence={"check": check, "reason": reason,
                  "action": "s1_read", "blocked": True},
    )

    # A14 still requires a card-shaped record of the block. Stage 1 is
    # zero-network, so no request act exists; insert directly.
    blocked_card = {
        "stage": STAGE,
        "entry": "stage-1",
        "link": None,
        "action": "LIST",
        "reachable": False,
        "verdict": "missing",
        "evidence": {"check": check, "reason": reason, "blocked": True},
        "next": {"action": "operator: provide --input-dir",
                 "reason": "A1: cannot read artifact with no readable input dir"},
    }
    card_id = None
    try:
        cards_mod.validate(blocked_card)
        card_id = persist.insert_card(blocked_card)
        blocked_card["id"] = card_id
    except Exception:
        pass
    return {
        "cards": [blocked_card] if card_id is not None else [],
        "blocked": True,
        "reason": reason,
        "summary": f"stage 1 blocked: {reason}",
    }