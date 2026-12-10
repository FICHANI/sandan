"""
Owner: index/cards.py. Axioms: A5, A11, A14.

Two validators:
  - validate(card)       — STRICT. Raises on missing/wrong required field.
                           This is the A14 backend gate ("Backend rejects a 
                           card missing entry, reachable, evidence, verdict, or next").
  - validate_soft(card)  — ADVISORY. Returns a list of warning strings; never
                           raises. Flags semantic gaps that are legal but
                           suspicious (e.g. verdict=finding with empty
                           evidence, entry that looks like a path not a URL).

reachable is tri-state and MUST NOT be coerced:
    True / False / None (inconclusive). Identity checks, not ==.
"""

from __future__ import annotations

import json
import re
from typing import Any


REQUIRED_FIELDS = ("entry", "reachable", "evidence", "verdict", "next")
VALID_VERDICTS = frozenset({
    "finding", "gated", "stub", "missing", "inconclusive",
})
MAX_ENTRY_LEN = 4096
MAX_EVIDENCE_BYTES = 1_048_576          # matches cfg default max_input_bytes

_ENTRY_LIKE_URL = re.compile(r"^(https?|wss?)://[^\s]+$", re.IGNORECASE)
_ENTRY_LIKE_HOSTPORT = re.compile(r"^[^\s/:]+:\d{1,5}(/.*)?$")
_ENTRY_LIKE_STAGE = re.compile(r"^stage(-[1-5])?$|^stage-[1-5]$")


class CardValidationError(Exception):
    """Card failed STRICT schema validation (A14 gate)."""


# ---------------------------------------------------------------------------
# Strict
# ---------------------------------------------------------------------------

def _check_reachable(v: Any) -> None:
    if v is True or v is False or v is None:
        return
    raise CardValidationError(
        f"reachable must be True, False, or None; got {v!r} ({type(v).__name__})"
    )


def _check_verdict(v: Any) -> None:
    if v not in VALID_VERDICTS:
        raise CardValidationError(
            f"verdict must be one of {sorted(VALID_VERDICTS)}; got {v!r}"
        )


def _check_entry(v: Any) -> None:
    if not isinstance(v, str) or not v.strip():
        raise CardValidationError("entry must be a non-empty string")
    if len(v) > MAX_ENTRY_LEN:
        raise CardValidationError(
            f"entry exceeds {MAX_ENTRY_LEN} chars (got {len(v)})"
        )


def _check_evidence(v: Any) -> None:
    if not isinstance(v, dict):
        raise CardValidationError(
            f"evidence must be a dict; got {type(v).__name__}"
        )
    if not v:
        raise CardValidationError("evidence must be non-empty (A14)")


def _check_next(v: Any) -> None:
    if not isinstance(v, dict):
        raise CardValidationError("next must be a dict {action, reason}")
    for k in ("action", "reason"):
        if k not in v:
            raise CardValidationError(f"next missing required key: {k}")
        if not isinstance(v[k], str) or not v[k].strip():
            raise CardValidationError(f"next.{k} must be a non-empty string")


def build(
    *,
    stage: int,
    entry: str,
    reachable: bool | None,
    evidence: dict,
    verdict: str,
    next: dict,
    link: str | None = None,
    action: str | None = None,
    card_id: Any = None,
) -> dict:
    card = {
        "id": card_id,
        "stage": stage,
        "entry": entry,
        "link": link,
        "action": action,
        "reachable": reachable,
        "verdict": verdict,
        "evidence": evidence,
        "next": next,
    }
    validate(card)
    return card


def validate(card: dict) -> None:
    if not isinstance(card, dict):
        raise CardValidationError(
            f"card must be a dict; got {type(card).__name__}"
        )
    for f in REQUIRED_FIELDS:
        if f not in card:
            raise CardValidationError(f"missing required field: {f}")
    _check_entry(card["entry"])
    _check_reachable(card["reachable"])
    _check_verdict(card["verdict"])
    _check_evidence(card["evidence"])
    _check_next(card["next"])


# ---------------------------------------------------------------------------
# Soft (advisory)
# ---------------------------------------------------------------------------
def validate_soft(card: dict) -> list[str]:
    """Return advisory warnings. Never raises. Empty = nothing to flag.

    Legal-but-suspicious conditions only. A card that passes strict
    validation but produces warnings here is accepted by persist — the
    warnings are for operator attention and for tests that assert quality
    on cards from the shipped stages.
    """
    warnings: list[str] = []
    if not isinstance(card, dict):
        return [f"card is not a dict ({type(card).__name__})"]

    verdict = card.get("verdict")
    reachable = card.get("reachable")
    evidence = card.get("evidence")
    entry = card.get("entry")
    nxt = card.get("next")

    # -- entry shape -----------------------------------------------------
    if isinstance(entry, str) and entry.strip():
        looks_url = _ENTRY_LIKE_URL.match(entry) is not None
        looks_hp = _ENTRY_LIKE_HOSTPORT.match(entry) is not None
        looks_stage = _ENTRY_LIKE_STAGE.match(entry) is not None
        if not (looks_url or looks_hp or looks_stage):
            warnings.append(
                f"entry {entry!r} does not look like URL, host:port, "
                f"or stage-N marker"
            )

    # -- verdict / reachability consistency ------------------------------
    if verdict == "finding" and reachable is False:
        warnings.append(
            "verdict=finding with reachable=False — a finding on an "
            "unreachable target is suspicious"
        )
    if verdict in ("gated", "stub") and reachable is False:
        warnings.append(
            f"verdict={verdict} with reachable=False — "
            f"gates and stubs imply the surface exists"
        )

    # -- per-verdict evidence content (A5) --------------------------------
    if isinstance(evidence, dict):
        if verdict == "missing":
            if not any(k in evidence for k in (
                "method", "method_statement", "reason", "check", "error",
                "attempts", "paths_checked", "targets",
            )):
                warnings.append(
                    "verdict=missing has no method/attempt evidence (A5)"
                )
        if verdict == "gated":
            if not any(k in evidence for k in (
                "allow", "signal", "status", "gated_signals",
            )):
                warnings.append(
                    "verdict=gated names no gate signal in evidence (A3)"
                )
        if verdict == "stub":
            if not any(k in evidence for k in (
                "status", "signal", "stub_signals", "reason",
            )):
                warnings.append(
                    "verdict=stub names no stub evidence (A3)"
                )
        if verdict == "finding":
            if not any(k in evidence for k in (
                "claim", "reals", "signal", "paths_checked", "targets",
            )):
                warnings.append(
                    "verdict=finding has no claim/reals/signal (A14)"
                )

        # -- size bound --------------------------------------------------
        try:
            size = len(json.dumps(evidence, separators=(",", ":")))
            if size > MAX_EVIDENCE_BYTES:
                warnings.append(
                    f"evidence size {size}B > {MAX_EVIDENCE_BYTES}B "
                    f"recommended bound"
                )
        except Exception:
            pass

    # -- next shape ------------------------------------------------------
    if isinstance(nxt, dict):
        action = nxt.get("action", "")
        if not isinstance(action, str):
            warnings.append("next.action is not a string")
        elif not action.strip():
            warnings.append("next.action is empty")

    return warnings