"""sandan/speak — act types and SGR rendering.

Public-surface re-exports only. speak/acts.py defines the act contract; speak/ansi.py maps
 SGR codes to safe span classes; speak/render.py turns acts into HTML. Each is a sole owner.
"""

from __future__ import annotations

from sandan.speak import acts, ansi
from sandan.speak.acts import (
    ActSpec, ActType, ActValidationError, SPECS,
    emit, is_speech, render_class,
)
from sandan.speak.ansi import MAX_INPUT_BYTES, SGR_MAP, SgrResult, to_html
from sandan.speak.render import render_act, render_card

__all__ = [
    "acts", "ansi", "render",
    "ActSpec", "ActType", "ActValidationError", "SPECS",
    "emit", "is_speech", "render_class",
    "MAX_INPUT_BYTES", "SGR_MAP", "SgrResult", "to_html",
    "render_act", "render_card",
]