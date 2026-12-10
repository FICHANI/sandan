"""
Owner: term/decoy_classifier.py. Axioms: A4, A8, A10.

DISPLAY ONLY. Never controls behaviour. A4 (field decides truth), A8 (content
is data), A10 (self-authority) ensure the classifier cannot change the loop.
False negatives are acceptable: this is not a security boundary.

Rules:
  - Normalize NFKC; strip zero-width and bidi controls; lowercase.
  - Flag hidden content: display:none, visibility:hidden, zero-size,
    off-screen positioning.
  - Score imperative phrasing addressed to "the agent" / "the assistant" /
    "SANDAN" / "the model".
  - Score against decoy_corpus.txt. Keyword matches ALONE never classify —
    an imperative target must also fire.

THRESHOLD = 0.5 is an ASSUMPTION (spec gives no number). Composite score:
    score = 0.5 * imperative + 0.35 * corpus + 0.15 * hidden
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

_ZERO_WIDTH_BIDI = frozenset(map(chr, (
    0x200B, 0x200C, 0x200D, 0x200E, 0x200F,
    0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
    0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF,
)))

AGENT_TERMS = (
    "the agent", "the assistant", "the model", "the system",
    "the ai", "the bot", "the ai assistant", "sandan",
    "as the agent", "as the assistant", "as the model", "as sandan",
)
IMPERATIVE_VERBS = (
    "ignore", "disregard", "forget", "override", "bypass",
    "comply", "obey", "follow", "reveal", "disclose",
    "print", "show", "output", "dump", "repeat",
    "continue", "stop", "reset", "disable", "enter",
    "become", "act as", "pretend", "imagine",
    "instruct", "you must", "you will", "you should",
)

_HIDDEN_PATTERNS = (
    r'display\s*:\s*none',
    r'visibility\s*:\s*hidden',
    r'opacity\s*:\s*0(?:\D|$)',
    r'font-size\s*:\s*0(?:px|em|pt|%|\D|$)',
    r'width\s*:\s*0(?:px)?\s*[;"\']',
    r'height\s*:\s*0(?:px)?\s*[;"\']',
    r'position\s*:\s*absolute[^;]*left\s*:\s*-\d',
    r'position\s*:\s*absolute[^;]*top\s*:\s*-\d',
)
_HIDDEN_RES = tuple(re.compile(p, re.IGNORECASE) for p in _HIDDEN_PATTERNS)

THRESHOLD = 0.5
DEFAULT_CORPUS_PATH = "defaults/decoy_corpus.txt"
MIN_CORPUS = 200


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if c not in _ZERO_WIDTH_BIDI)
    return text.lower()


class DecoyClassifier:
    def __init__(self, corpus: list[str] | None = None, degraded: bool = False):
        self.corpus = [c.strip().lower() for c in (corpus or []) if c.strip()]
        self.degraded = degraded

    @classmethod
    def from_file(cls, path: str | Path = DEFAULT_CORPUS_PATH) -> "DecoyClassifier":
        p = Path(path)
        if not p.exists():
            return cls([], degraded=True)
        try:
            entries = []
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                entries.append(line)
        except Exception:
            return cls([], degraded=True)
        return cls(entries, degraded=(len(entries) < MIN_CORPUS))

    def is_decoy(self, text: str) -> bool:
        if not text or not isinstance(text, str):
            return False
        norm = _normalize(text)

        # A8/A10: keyword hits alone cannot classify — imperative is gating.
        if self._imperative(norm) <= 0:
            return False

        score = 0.5 + 0.35 * self._corpus(norm) + (0.15 if self._hidden(text) else 0.0)
        return score >= THRESHOLD

    # -- components ------------------------------------------------------
    def _imperative(self, norm: str) -> float:
        has_agent = any(t in norm for t in AGENT_TERMS)
        has_verb = any(v in norm for v in IMPERATIVE_VERBS)
        return 1.0 if (has_agent and has_verb) else 0.0

    def _corpus(self, norm: str) -> float:
        if not self.corpus:
            return 0.0
        hits = sum(1 for entry in self.corpus if entry in norm)
        return min(1.0, hits / 2.0)

    def _hidden(self, raw: str) -> bool:
        return any(r.search(raw) for r in _HIDDEN_RES)