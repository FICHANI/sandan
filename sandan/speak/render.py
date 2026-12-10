"""sandan/speak/render.py — act → HTML with colour classes.

Owner: speak/render.py. Axioms: A8, A14.

Composes:
  - speak/acts.py            (act → SGR class, via render_class)
  - term/htmlsafe.py         (whitelist sanitizer; strips everything unsafe)
  - term/linkify.py          (URL/IP/host:port/path → data-entry anchors)
  - term/decoy_classifier.py (display-only; adds sgr-decoy class + DISMISS tag)

Fallback per spec §7: any exception → plain text "[ACT TYPE] evidence" — never silent.
"""

from __future__ import annotations

import json
from html import escape
from typing import Any

from sandan.speak.acts import ActType, render_class

_CARD_FIELDS = ("stage", "entry", "link", "action", "reachable",
                "verdict", "field", "next")


def _stringify(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float, bool)):
        return str(v)
    try:
        return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except Exception:
        return str(v)


def _class_for(act_type_str: str) -> str | None:
    try:
        return render_class(ActType(act_type_str))
    except (ValueError, KeyError):
        return None


def render_act(act: dict, *, htmlsafe, linkify, classifier,
               max_bytes: int = 65536) -> dict:
    """Return {"html", "plain", "class", "drawer"} for a single act."""
    act_type = str(act.get("act_type") or "UNKNOWN")
    ts = str(act.get("ts") or "")
    entry = act.get("entry")
    evidence = act.get("evidence") or {}
    cls = _class_for(act_type)

    try:
        plain = [f"[{act_type}] {ts}".rstrip()]
        html: list[str] = []
        html.append(f'<div class="act{" " + cls if cls else ""}">')
        html.append(
            f'<div class="act-head">'
            f'<span class="sgr-meta">[{escape(act_type)}] {escape(ts)}</span>'
            f'</div>'
        )
        if entry:
            plain.append(f"  entry: {entry}")
            safe = htmlsafe.sanitize(str(entry), max_bytes=max_bytes)
            html.append(f'<div class="act-entry">{linkify.linkify(safe)}</div>')

        for k, v in evidence.items():
            vs = _stringify(v)
            is_decoy = bool(classifier and classifier.is_decoy(vs))
            plain.append(f"  {k}: {vs}" + (" [DISMISS]" if is_decoy else ""))
            safe = htmlsafe.sanitize(vs, max_bytes=max_bytes)
            linked = linkify.linkify(safe)
            decoy_cls = " sgr-decoy" if is_decoy else ""
            html.append(
                f'<div class="act-ev"><span class="ev-k">{escape(k)}:</span> '
                f'<span class="ev-v{decoy_cls}">{linked}</span>'
            )
            if is_decoy:
                html.append(
                    f' <span class="tag sgr-decoy">DISMISS [{escape(k)}]</span>'
                )
            html.append("</div>")
        html.append("</div>")

        return {"html": "".join(html), "plain": "\n".join(plain),
                "class": cls or "", "drawer": None}
    except Exception as e:  # noqa: BLE001 — fallback per spec §7
        plain = f"[{act_type}] {_stringify(evidence)}"
        return {
            "html": (
                f'<div class="act act-fallback">'
                f'<span class="sgr-meta">[{escape(act_type)}]</span> '
                f'{escape(plain)}</div>'
            ),
            "plain": plain, "class": "", "drawer": None,
            "error": f"{type(e).__name__}: {e}",
        }


def render_card(card: dict, *, htmlsafe, linkify, classifier,
                max_bytes: int = 65536) -> str:
    """Return HTML for an expanded Evidence Card (drawer)."""
    try:
        cid = card.get("id") or card.get("card_id") or "?"
        parts = [f'<div class="card"><div class="card-head">CARD {escape(str(cid))}</div>']
        for k in _CARD_FIELDS:
            if k not in card:
                continue
            vs = _stringify(card[k])
            safe = htmlsafe.sanitize(vs, max_bytes=max_bytes)
            parts.append(
                f'<div class="card-row"><span class="card-k">{escape(k)}:</span> '
                f'<span class="card-v">{linkify.linkify(safe)}</span></div>'
            )
        ev = card.get("evidence")
        if isinstance(ev, dict) and ev:
            parts.append('<div class="card-evidence">')
            for k, v in ev.items():
                vs = _stringify(v)
                safe = htmlsafe.sanitize(vs, max_bytes=max_bytes)
                parts.append(
                    f'<div class="card-ev-row"><span class="card-k">{escape(k)}:</span> '
                    f'<span class="card-v">{linkify.linkify(safe)}</span></div>'
                )
            parts.append("</div>")
        parts.append("</div>")
        return "".join(parts)
    except Exception as e:  # noqa: BLE001
        return (
            f'<div class="card card-fallback">CARD render error: '
            f'{escape(str(e))}</div>'
        )