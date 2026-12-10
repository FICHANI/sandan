"""sandan/speak/acts.py — act types: the only speech SANDAN produces.

Owner: speak/acts.py. Axioms: A12 (speaks before asked), A10, A16 (acts written first).

Two categories:
  - Speech acts (spec §3): INDEX, CLAIM, VERDICT, DISMISS, NEGATIVE, HANDOFF,
    BAIT, TAUNT, BLUFF, CONCEDE, REFUSE, REJECT. (Spec typo'd BLUFF as "BLAFF"
    in the §3 file view; the §3 act list and §5.2 map use BLUFF.)
  - System acts (infrastructure): BOOT, REQUEST, REQUEST-REFUSED, DEMO,
    DEFAULT-REPAIRED, TOKEN-REGENERATED, PAUSED, RESUMED, STOPPED, CHECKPOINT,
    DEGRADED, INTERRUPTED. Emitted by core.resume, core.persist, security.auth,
    security.scope, core.state, net/oracles, net/baseline.

A12 (minimum speech rate) is enforced by core.loop, not here.

TAUNT and BLUFF are reserved: the spec lists them but does not define their
fields or colour class. They stay in the enum with status="reserved" so they
cannot be silently reused or renumbered (same pattern as axioms A9/A15).
"""
from __future__ import annotations

import enum
from dataclasses import dataclass


class ActValidationError(Exception):
    """Act failed schema validation before write (A14)."""


class ActType(str, enum.Enum):
    # -- Speech acts (spec §3) -------------------------------------------
    INDEX = "INDEX"
    CLAIM = "CLAIM"
    VERDICT = "VERDICT"
    DISMISS = "DISMISS"
    NEGATIVE = "NEGATIVE"
    HANDOFF = "HANDOFF"
    BAIT = "BAIT"
    TAUNT = "TAUNT"           # reserved (spec §3 only)
    BLUFF = "BLUFF"           # reserved (spec §3 only, spelled BLAFF there)
    CONCEDE = "CONCEDE"
    REFUSE = "REFUSE"
    REJECT = "REJECT"

    # -- System acts (infrastructure) ------------------------------------
    BOOT = "BOOT"
    REQUEST = "REQUEST"                    # WAL request act (spec §4.2)
    REQUEST_REFUSED = "REQUEST-REFUSED"    # WAL response, no network attempted
    DEMO = "DEMO"
    DEFAULT_REPAIRED = "DEFAULT-REPAIRED"
    TOKEN_REGENERATED = "TOKEN-REGENERATED"
    PAUSED = "PAUSED"
    RESUMED = "RESUMED"
    STOPPED = "STOPPED"
    CHECKPOINT = "CHECKPOINT"
    DEGRADED = "DEGRADED"
    INTERRUPTED = "INTERRUPTED"


@dataclass(frozen=True)
class ActSpec:
    """Per-act contract. required_evidence is checked by emit()."""
    sgr_class: str | None             # spec §5.2 class name; None = unassigned
    required_evidence: tuple[str, ...]
    status: str                       # "active" | "reserved" | "system"


# Colour classes are exactly the nine in spec §5.2. Codes:
#   sgr-info    = 36      sgr-ok     = 32      sgr-warn = 33
#   sgr-err     = 31      sgr-find   = 1;32    sgr-decoy = 2
#   sgr-verdict = 35      sgr-link   = 4;36    sgr-meta = 90
#
# BAIT and CONCEDE are not named in the §5.2 map. Assignments below are
# ASSUMPTION. TAUNT and BLUFF stay unassigned (reserved).
SPECS: dict[ActType, ActSpec] = {
    ActType.INDEX:     ActSpec("sgr-info",    ("entry",),                           "active"),
    ActType.CLAIM:     ActSpec("sgr-ok",      ("entry", "claim"),                   "active"),
    ActType.VERDICT:   ActSpec("sgr-verdict", ("card_id", "verdict", "next"),       "active"),
    ActType.DISMISS:   ActSpec("sgr-decoy",   ("entry", "field", "source"),         "active"),
    # A5: a negative is a claim and needs a method behind it.
    ActType.NEGATIVE:  ActSpec("sgr-warn",    ("entry", "claim", "method"),         "active"),
    ActType.HANDOFF:   ActSpec("sgr-info",    ("from", "to", "reason"),             "active"),
    # ASSUMPTION: BAIT is exploratory; §5.2 gives no class. Use sgr-info.
    ActType.BAIT:      ActSpec("sgr-info",    ("entry", "reason"),                  "active"),
    ActType.TAUNT:     ActSpec(None,          (),                                   "reserved"),
    ActType.BLUFF:     ActSpec(None,          (),                                   "reserved"),
    # ASSUMPTION: CONCEDE is an admission; render in meta (provenance tone).
    ActType.CONCEDE:   ActSpec("sgr-meta",    ("reason",),                          "active"),
    ActType.REFUSE:    ActSpec("sgr-err",     ("reason",),                          "active"),
    ActType.REJECT:    ActSpec("sgr-err",     ("check",),                           "active"),
    # System acts carry structured evidence but impose no schema on it.
    ActType.BOOT:               ActSpec(None, (), "system"),
    ActType.REQUEST:            ActSpec(None, (), "system"),
    ActType.REQUEST_REFUSED:    ActSpec(None, (), "system"),
    ActType.DEMO:               ActSpec(None, (), "system"),
    ActType.DEFAULT_REPAIRED:   ActSpec(None, (), "system"),
    ActType.TOKEN_REGENERATED:  ActSpec(None, (), "system"),
    ActType.PAUSED:             ActSpec(None, (), "system"),
    ActType.RESUMED:            ActSpec(None, (), "system"),
    ActType.STOPPED:            ActSpec(None, (), "system"),
    ActType.CHECKPOINT:         ActSpec(None, (), "system"),
    ActType.DEGRADED:           ActSpec(None, (), "system"),
    ActType.INTERRUPTED:        ActSpec(None, (), "system"),
}


def render_class(act_type: ActType) -> str | None:
    """Return the spec §5.2 class name for render.py, or None if reserved."""
    return SPECS[act_type].sgr_class


def is_speech(act_type: ActType) -> bool:
    """Speech acts count toward A12; system acts do not."""
    return SPECS[act_type].status == "active"


def validate(act_type: ActType, evidence: dict | None) -> None:
    """Raise ActValidationError if required fields are missing (A14)."""
    spec = SPECS[act_type]
    if spec.status == "reserved":
        raise ActValidationError(
            f"{act_type.value}: reserved act type — spec §3 lists it but does "
            f"not define its fields; do not emit until §12 owner resolves"
        )
    ev = evidence or {}
    missing = [f for f in spec.required_evidence if f not in ev]
    if missing:
        raise ActValidationError(
            f"{act_type.value}: missing required evidence {missing}"
        )


def emit(persist, act_type: ActType, *, entry=None, evidence=None,
         stage=None, status="done"):
    """Validate then write via persist (WAL + fsync). Return the act id."""
    validate(act_type, evidence)
    return persist.insert_act(
        stage=stage,
        act_type=act_type.value,
        entry=entry,
        status=status,
        evidence=evidence,
    )