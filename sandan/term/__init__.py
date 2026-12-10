"""sandan/term — terminal: WebSocket, command router, sanitizer, linkify, classifier.

Public-surface re-exports only. Each submodule is a sole owner.

    from sandan.term import ws as term_ws
    term_ws.mount(app, auth=..., scope=..., persist=..., state=..., loop=..., cfg=...)
"""

from __future__ import annotations

from sandan.term import commands, decoy_classifier, htmlsafe, linkify, ws
from sandan.term.decoy_classifier import DecoyClassifier
from sandan.term.linkify import linkify as linkify_html

__all__ = [
    "commands", "decoy_classifier", "htmlsafe", "linkify", "ws",
    "DecoyClassifier",
    "linkify_html",
]