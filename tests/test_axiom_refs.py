"""tests/test_axiom_refs.py — A<n> references must exist in axioms.txt.

The reference check is bounded to `sandan/` and `defaults/` so test files'
own mentions of "A1-A16" ranges do not cause false positives that would
block the build for the wrong reason.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
AXIOM_FILE = ROOT / "defaults" / "axioms.txt"
REF_RE = re.compile(r"\bA([0-9]{1,2})\b")
EXPECTED_IDS = {f"A{i}" for i in range(1, 17)}
RESERVED = {"A9", "A15"}


def _load_axioms() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for line in AXIOM_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 3 and parts[0].startswith("A"):
            out[parts[0]] = {"text": parts[1], "status": parts[2]}
    return out


def test_all_16_present():
    ids = set(_load_axioms())
    missing = EXPECTED_IDS - ids
    assert not missing, f"missing IDs: {sorted(missing)}"


def test_reserved_status():
    ids = _load_axioms()
    for ax in RESERVED:
        assert ids[ax]["status"] == "reserved", f"{ax} should be reserved"


def test_active_status():
    ids = _load_axioms()
    for ax in EXPECTED_IDS - RESERVED:
        assert ids[ax]["status"] == "active", f"{ax} should be active"


def test_no_references_to_missing_ids():
    ids = set(_load_axioms())
    missing: list[str] = []
    for root in (ROOT / "sandan", ROOT / "defaults"):
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in {".py", ".txt", ".html", ".yaml"}:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            for m in REF_RE.finditer(text):
                n = int(m.group(1))
                if not (1 <= n <= 16):
                    continue  # out-of-range: not an axiom reference
                ref = f"A{n}"
                if ref not in ids:
                    missing.append(f"{path.relative_to(ROOT)}:{ref}")
    assert not missing, f"references to missing IDs: {missing}"