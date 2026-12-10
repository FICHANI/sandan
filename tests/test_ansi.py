"""tests/test_ansi.py — unterminated SGR, nested codes, raw HTML in payloads."""
from __future__ import annotations

import pytest


def test_unterminated_sgr_closed_at_eol():
    from sandan.speak.ansi import to_html
    r = to_html("\x1b[36mhello")
    assert '<span class="sgr-info">hello</span>' in r.html
    assert r.html.count("<span") == r.html.count("</span>")
    assert not r.truncated


def test_reset_closes_span():
    from sandan.speak.ansi import to_html
    r = to_html("\x1b[36mhello\x1b[0m world")
    assert '<span class="sgr-info">hello</span>' in r.html
    assert " world" in r.html


def test_nested_codes_flatten_to_innermost():
    from sandan.speak.ansi import to_html
    # (1,4,36) has no exact match; fallback to (36,) -> sgr-info
    r = to_html("\x1b[1;4;36mx")
    assert '<span class="sgr-info">x</span>' in r.html


def test_unknown_code_drops_silently():
    from sandan.speak.ansi import to_html
    r = to_html("\x1b[999mhello")
    assert "hello" in r.html
    assert "<span" not in r.html


def test_raw_html_escaped_inside_payload():
    from sandan.speak.ansi import to_html
    r = to_html("\x1b[31m<script>alert(1)</script>\x1b[0m")
    assert "&lt;script&gt;" in r.html
    assert "<script>" not in r.html


def test_overlength_truncated_flag():
    from sandan.speak.ansi import to_html, MAX_INPUT_BYTES
    text = "x" * (MAX_INPUT_BYTES + 1000)
    r = to_html(text)
    assert r.truncated is True


def test_zero_then_code_normalizes():
    from sandan.speak.ansi import to_html
    r = to_html("\x1b[0;32mgreen\x1b[0m")
    assert '<span class="sgr-ok">green</span>' in r.html


def test_sgr_find_bold_green():
    from sandan.speak.ansi import to_html
    r = to_html("\x1b[1;32mfound\x1b[0m")
    assert '<span class="sgr-find">found</span>' in r.html