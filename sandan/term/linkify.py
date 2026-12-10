"""
Owner: term/linkify.py. Axioms: A8 (content is data).

Runs on the OUTPUT of htmlsafe.sanitize (well-formed, safe HTML). Only text
segments between tags are scanned — link text never lands inside attributes.
Produced anchors carry data-entry only: no href, no navigation .
One click opens the Entry Card in the drawer; it does not navigate.
"""

from __future__ import annotations

import re
from html import escape

_URL_RE = re.compile(r'\bhttps?://[^\s<>"\']+', re.IGNORECASE)
_IPV4 = r'(?:\d{1,3}\.){3}\d{1,3}'
_IPV4_PORT_RE = re.compile(rf'\b{_IPV4}:\d{{1,5}}\b')
_HOST_PORT_RE = re.compile(
    r'\b(?:[A-Za-z][A-Za-z0-9-]*\.)+[A-Za-z]{2,}:\d{1,5}\b'
)
_IPV4_RE = re.compile(rf'\b{_IPV4}\b')
_PATH_RE = re.compile(r'(?<![\w/])/[A-Za-z0-9._~:/?#@!$&\'()*+,;=%-]+')

# Ordered: longest patterns first.
_PATTERNS = (_URL_RE, _IPV4_PORT_RE, _HOST_PORT_RE, _IPV4_RE, _PATH_RE)
_TAG_SPLIT = re.compile(r'(<[^>]*>)')


def _anchor(target: str) -> str:
    safe_h = escape(target, quote=True)
    return (
        f'<a data-entry="{safe_h}" role="link" tabindex="0">'
        f'{escape(target)}</a>'
    )


def _linkify_text(seg: str) -> str:
    tokens: list[tuple[str, str]] = [("text", seg)]
    for pattern in _PATTERNS:
        new_tokens: list[tuple[str, str]] = []
        for kind, chunk in tokens:
            if kind != "text":
                new_tokens.append((kind, chunk))
                continue
            last = 0
            for m in pattern.finditer(chunk):
                if m.start() > last:
                    new_tokens.append(("text", chunk[last:m.start()]))
                new_tokens.append(("link", m.group(0)))
                last = m.end()
            if last < len(chunk):
                new_tokens.append(("text", chunk[last:]))
        tokens = new_tokens
    return "".join(
        _anchor(s) if kind == "link" else s for kind, s in tokens
    )


def linkify(html: str) -> str:
    """Wrap detectable targets in data-entry anchors."""
    if not html:
        return ""
    if not isinstance(html, str):
        html = str(html)
    parts = _TAG_SPLIT.split(html)
    out: list[str] = []
    for i, part in enumerate(parts):
        out.append(part if i % 2 == 1 else _linkify_text(part))
    return "".join(out)