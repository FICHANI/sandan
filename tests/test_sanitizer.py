"""tests/test_sanitizer.py — hostile corpus, mutation XSS, oversized input."""
from __future__ import annotations

import pytest


def test_script_removed_with_content():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize("<script>alert(1)</script>Hello")
    assert "alert" not in out
    assert "<script" not in out.lower()
    assert "Hello" in out


def test_style_removed_with_content():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize("<style>body{color:red}</style>text")
    assert "color:red" not in out
    assert "text" in out


def test_iframe_removed():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize('<iframe src="x"></iframe>Hi')
    assert "<iframe" not in out.lower()
    assert "Hi" in out


def test_object_svg_form_input_removed():
    from sandan.term import htmlsafe
    for tag in ("object", "svg", "form", "input"):
        payload = f"<{tag}>bad</{tag}>safe"
        out = htmlsafe.sanitize(payload)
        assert f"<{tag}" not in out.lower(), f"{tag} survived: {out!r}"
        assert "safe" in out


def test_nested_dangerous_removed():
    from sandan.term import htmlsafe
    payload = "<div><script>bad</script></div><p>ok</p>"
    out = htmlsafe.sanitize(payload)
    assert "bad" not in out
    assert "ok" in out


def test_allowed_tags_preserved():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize("<p><b>x</b> <i>y</i></p>")
    assert "<p>" in out
    assert "<b>x</b>" in out
    assert "<i>y</i>" in out


def test_onclick_stripped():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize('<p onclick="alert(1)">Safe</p>')
    assert "onclick" not in out
    assert "<p>Safe</p>" in out


def test_href_stripped():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize('<a href="javascript:alert(1)">x</a>')
    assert "href" not in out
    assert "javascript" not in out
    assert "<a>x</a>" in out


def test_class_filtered_to_sgr_only():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize('<span class="sgr-info foo">x</span>')
    assert 'class="sgr-info"' in out
    assert "foo" not in out


def test_unknown_class_removed():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize('<span class="sgr-evil">x</span>')
    assert 'class="sgr-evil"' not in out
    assert "<span>x</span>" in out


def test_oversized_truncated():
    from sandan.term import htmlsafe
    big = "<p>" + "x" * 200_000 + "</p>"
    out = htmlsafe.sanitize(big, max_bytes=1000)
    assert len(out.encode("utf-8")) <= 2000


def test_entity_trick_preserved_literal():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize("&lt;script&gt;not real")
    assert "script" in out  # literal text, not a tag


def test_mutation_xss_via_noscript():
    from sandan.term import htmlsafe
    payload = '<noscript><p title="</noscript><img src=x onerror=alert(1)>">'
    out = htmlsafe.sanitize(payload)
    assert "alert" not in out
    assert "onerror" not in out


def test_comment_stripped():
    from sandan.term import htmlsafe
    out = htmlsafe.sanitize("<p>before<!-- -->after</p>")
    assert "<!--" not in out
    assert "before" in out
    assert "after" in out