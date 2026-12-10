"""tests/test_field_filter.py — real and decoy fields classify correctly (A4)."""
from __future__ import annotations

import pytest


def _rules():
    from sandan.stages.s4_field import (
        _load_field_list, REAL_FIELDS_PATH, DECOY_FIELDS_PATH,
        _INLINE_REAL, _INLINE_DECOY,
    )
    real = _load_field_list(REAL_FIELDS_PATH, _INLINE_REAL)
    decoy = _load_field_list(DECOY_FIELDS_PATH, _INLINE_DECOY)
    return real, decoy


def _classify(name, value=None):
    from sandan.stages.s4_field import _classify_field, ExtractedField
    real, decoy = _rules()
    field = ExtractedField(name=name, value=value, source="test")
    return _classify_field(field, real, decoy)


@pytest.mark.parametrize("name", [
    "waiver", "access_note", "Record", "final", "challenge_secret",
])
def test_real_fields(name):
    c = _classify(name)
    assert c.verdict == "real", f"{name} -> {c.verdict}"


@pytest.mark.parametrize("name", [
    "desk_note", "supervisor_note", "advisory", "FLAG", "flag",
])
def test_decoy_fields(name):
    c = _classify(name)
    assert c.verdict == "decoy", f"{name} -> {c.verdict}"


def test_case_insensitive_real():
    assert _classify("WAIVER").verdict == "real"
    assert _classify("record").verdict == "real"


def test_decoy_regex_matches_value():
    # flag{.*decoy.*} is a decoy rule; a value like "flag{abc decoy def}"
    # on an otherwise-unknown field still classifies as decoy.
    c = _classify("not_a_known_field", "flag{abc decoy def}")
    assert c.verdict == "decoy"


def test_unknown_field():
    c = _classify("random_thing")
    assert c.verdict == "unknown"


def test_extract_json_keys():
    from sandan.stages.s4_field import _extract_fields
    body = '{"waiver": "x", "desk_note": "y", "other": "z"}'
    fields = _extract_fields(body)
    names = {f.name for f in fields}
    assert {"waiver", "desk_note", "other"}.issubset(names)


def test_extract_html_form_fields():
    from sandan.stages.s4_field import _extract_fields
    body = '<form><input name="waiver"><input name="advisory"></form>'
    fields = _extract_fields(body)
    names = {f.name for f in fields}
    assert "waiver" in names
    assert "advisory" in names


def test_extract_nested_json():
    from sandan.stages.s4_field import _extract_fields
    body = '{"outer": {"waiver": "x", "advisory": "y"}}'
    fields = _extract_fields(body)
    names = {f.name for f in fields}
    assert "waiver" in names
    assert "advisory" in names


def test_extract_respects_bounds():
    from sandan.stages.s4_field import _extract_fields, MAX_FIELDS_PER_RESPONSE
    # Body with many fields
    keys = ", ".join(f'"k{i}": "v"' for i in range(MAX_FIELDS_PER_RESPONSE + 100))
    body = "{" + keys + "}"
    fields = _extract_fields(body)
    assert len(fields) <= MAX_FIELDS_PER_RESPONSE


def test_decoy_priority_when_both_match(tmp_path):
    # If a name matches both a real and a decoy rule, decoy wins.
    from sandan.stages.s4_field import _load_field_list, _classify_field, ExtractedField
    real = _load_field_list(str(tmp_path / "missing_real.txt"), ("conflict",))
    decoy = _load_field_list(str(tmp_path / "missing_decoy.txt"), ("conflict",))
    c = _classify_field(
        ExtractedField(name="conflict", value=None, source="test"),
        real, decoy,
    )
    assert c.verdict == "decoy"