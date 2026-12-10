"""
Owner: speak/ansi.py. Axioms: A8. 
Hand-rolled component.

Contract:
  - Bound input length; truncate and report.
  - Close unterminated SGR at end of line.
  - Flatten nested codes to the innermost.
  - Escape raw HTML inside escape payloads (here: all text content).
  - Output classes limited to the spec §5.2 map.

Unsupported SGR codes are dropped from output but their surrounding text is
preserved. Inputs are UTF-8 bytes when truncation is required; broken
multi-byte boundaries become U+FFFD (a truncation flag is returned so the
caller can note it in an act).
"""

from __future__ import annotations

from typing import NamedTuple

# Spec §5.2 map. Key is the tuple of SGR params; value is the CSS class.
SGR_MAP: dict[tuple[int, ...], str] = {
    (36,):     "sgr-info",
    (32,):     "sgr-ok",
    (33,):     "sgr-warn",
    (31,):     "sgr-err",
    (1, 32):   "sgr-find",
    (2,):      "sgr-decoy",
    (35,):     "sgr-verdict",
    (4, 36):   "sgr-link",
    (90,):     "sgr-meta",
}

# ASSUMPTION: spec §5.2 says "bound input length" without a number. 64 KiB is
# a tight per-act bound; callers with a larger global limit (config
# max_input_bytes) should pre-truncate and note that separately.
MAX_INPUT_BYTES = 65536

_ESC = "\x1b"
_HTML_ESCAPE = {"&": "&amp;", "<": "&lt;", ">": "&gt;",
                '"': "&quot;", "'": "&#39;"}


class SgrResult(NamedTuple):
    html: str
    truncated: bool


def _escape_char(c: str) -> str:
    return _HTML_ESCAPE.get(c, c)


def _parse_params(s: str) -> tuple[int, ...]:
    """Parse the params between ESC[ and m. Empty -> (); invalid -> (-1,)."""
    if not s:
        return ()
    out: list[int] = []
    for part in s.split(";"):
        if part == "":
            out.append(0)
            continue
        try:
            out.append(int(part))
        except ValueError:
            return (-1,)
    return tuple(out)


def _strip_leading_zeros(params: tuple[int, ...]) -> tuple[int, ...]:
    i = 0
    while i < len(params) and params[i] == 0:
        i += 1
    return params[i:]


def _classify(params: tuple[int, ...]) -> str | None:
    """Map SGR params to a class. Returns "reset" for resets, None if unmapped."""
    if not params:
        return "reset"
    stripped = _strip_leading_zeros(params)
    if not stripped:
        return "reset"
    cls = SGR_MAP.get(stripped)
    if cls is not None:
        return cls
    # Fallback: if the tuple is e.g. (1,4,36) and 36 is mapped, honour the
    # innermost supported code. This keeps "bold+underline+cyan" as sgr-info.
    last_cls = SGR_MAP.get((stripped[-1],))
    if last_cls is not None:
        return last_cls
    return None


def to_html(text: str) -> SgrResult:
    """Convert SGR-annotated text to safe HTML. Never raises on bad input."""
    if not isinstance(text, str):
        text = str(text)

    truncated = False
    if len(text.encode("utf-8")) > MAX_INPUT_BYTES:
        text = text.encode("utf-8")[:MAX_INPUT_BYTES].decode("utf-8", errors="replace")
        truncated = True

    parts: list[str] = []
    current: str | None = None
    i, n = 0, len(text)

    while i < n:
        c = text[i]
        if c == _ESC and i + 1 < n and text[i + 1] == "[":
            end = text.find("m", i + 2)
            if end == -1:
                # Unterminated SGR sequence: drop the tail, close later.
                break
            params = _parse_params(text[i + 2:end])
            cls = _classify(params)
            if cls == "reset":
                if current is not None:
                    parts.append("</span>")
                    current = None
            elif cls is not None:
                if cls != current:
                    if current is not None:
                        parts.append("</span>")
                    parts.append(f'<span class="{cls}">')
                    current = cls
                # If cls == current, no-op (avoids redundant spans).
            # Unknown class: leave state unchanged; text still flows through.
            i = end + 1
        else:
            parts.append(_escape_char(c))
            i += 1

    if current is not None:
        parts.append("</span>")  # close unterminated span at end of line
    return SgrResult(html="".join(parts), truncated=truncated)