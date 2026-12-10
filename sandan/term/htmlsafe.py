"""
Owner: term/htmlsafe.py. Axioms: A8 (content is data).

Primary: bleach. Fallback: html.parser-based sanitizer with the
same whitelist and rules — used when bleach fails to import.

Whitelist:
  allowed tags:  p pre code span b i em strong br table tr td th ul ol li a
  dropped with contents: script style iframe object svg form input
    (also: embed link meta base template math noscript)
  allowed attributes: id (safe pattern), class (SGR classes only)
  href: stripped — linkify re-adds data-entry anchors, never href
  bounded input: over-length truncated; caller notes truncation via act
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

try:
    import bleach as _bleach
    HAVE_BLEACH = True
except Exception:  # pragma: no cover - bleach is a required dep
    _bleach = None
    HAVE_BLEACH = False

ALLOWED_TAGS = frozenset({
    "p", "pre", "code", "span", "b", "i", "em", "strong", "br",
    "table", "tr", "td", "th", "ul", "ol", "li", "a",
})
DROP_WITH_CONTENT = frozenset({
    "script", "style", "iframe", "object", "svg", "form", "input",
    "embed", "link", "meta", "base", "template", "math", "noscript",
})
SGR_CLASSES = frozenset({
    "sgr-info", "sgr-ok", "sgr-warn", "sgr-err", "sgr-find",
    "sgr-decoy", "sgr-verdict", "sgr-link", "sgr-meta",
})
_VOID = frozenset({"br", "hr", "img", "input", "meta", "link"})
#_CLASS_RE = re.compile(r'\bclass\s*=\s*"([^"<>]*)"', re.IGNORECASE)
_DROP_BLOCK_RE = re.compile(
    r"<(script|style|iframe|object|svg|form|math|template|noscript)\b"
    r"[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_DROP_SELF_RE = re.compile(
    r"<(input|embed|link|meta|base)\b[^>]*/?>",
    re.IGNORECASE,
)
_CLASS_RE = re.compile(r'\s+class\s*=\s*"([^"<>]*)"', re.IGNORECASE)
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")


def _truncate(text: str, max_bytes: int) -> tuple[str, bool]:
    if max_bytes <= 0:
        return "", True
    b = text.encode("utf-8")
    if len(b) <= max_bytes:
        return text, False
    return b[:max_bytes].decode("utf-8", errors="replace"), True


def _filter_classes(cls_value: str) -> str:
    return " ".join(c for c in cls_value.split() if c in SGR_CLASSES)


class _ParserSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip_depth = 0
        self.open_tags: list[str] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in DROP_WITH_CONTENT:
            self.skip_depth += 1
            return
        if self.skip_depth or tag not in ALLOWED_TAGS:
            return
        self.open_tags.append(tag)
        self.out.append(f"<{tag}{self._filter_attrs(attrs)}>")

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if tag in DROP_WITH_CONTENT or self.skip_depth or tag not in ALLOWED_TAGS:
            return
        a = self._filter_attrs(attrs)
        if tag in _VOID:
            self.out.append(f"<{tag}{a}/>")
        else:
            self.out.append(f"<{tag}{a}></{tag}>")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in DROP_WITH_CONTENT:
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth or tag not in ALLOWED_TAGS or tag not in self.open_tags:
            return
        while self.open_tags:
            t = self.open_tags.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                break

    def handle_data(self, data):
        if self.skip_depth:
            return
        self.out.append(
            data.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )

    def handle_entityref(self, name):
        if not self.skip_depth:
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if not self.skip_depth:
            self.out.append(f"&#{name};")

    def _filter_attrs(self, attrs) -> str:
        out = []
        for k, v in attrs:
            k = k.lower()
            if k == "id" and v and _ID_RE.match(v):
                out.append(f' id="{v}"')
            elif k == "class" and v:
                kept = _filter_classes(v)
                if kept:
                    out.append(f' class="{kept}"')
        return "".join(out)


def _parser_clean(html: str) -> str:
    p = _ParserSanitizer()
    p.feed(html)
    p.close()
    for t in reversed(p.open_tags):
        p.out.append(f"</{t}>")
    return "".join(p.out)


def _bleach_clean(html: str) -> str:
    # bleach.strip=True removes the tag but keeps its inner text. For the
    # DROP_WITH_CONTENT set we want the content gone too (spec §5.3:
    # "script, style, iframe, object, svg, form, input are removed with
    # their contents"). Pre-strip those blocks before bleach sees them.
    html = _DROP_BLOCK_RE.sub("", html)
    html = _DROP_SELF_RE.sub("", html)

    cleaned = _bleach.clean(
        html,
        tags=list(ALLOWED_TAGS),
        attributes={"*": ["id", "class"]},
        protocols=[],           # empty: href values cannot survive
        strip=True,
        strip_comments=True,
    )

    def repl(m):
        kept = _filter_classes(m.group(1))
        return f' class="{kept}"' if kept else ""

    return _CLASS_RE.sub(repl, cleaned)


def sanitize(html: str, *, max_bytes: int = 65536) -> str:
    """Return safe HTML. Never raises; worst case returns escaped text."""
    if html is None:
        return ""
    if not isinstance(html, str):
        html = str(html)
    html, _ = _truncate(html, max_bytes)
    if HAVE_BLEACH:
        try:
            return _bleach_clean(html)
        except Exception:
            pass
    return _parser_clean(html)