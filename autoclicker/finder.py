"""One place that turns a Target into a match on a captured frame, shared by
the watch engine, the run engine and the one-shot CLI commands."""
from __future__ import annotations

from typing import Optional

from . import ai_matcher, matcher
from .config import Settings, Target
from .matcher import MatchResult


def find_target(frame, offset, target: Target, settings: Settings, ignore_text_line=None) -> Optional[MatchResult]:
    """Look for `target` in `frame` (as returned by capture.grab). Returns the
    match in screen coordinates, or None. Matcher errors (missing template
    file, Tesseract not installed, API errors) propagate to the caller.
    `ignore_text_line(line)` lets text matching skip whole OCR lines."""
    if target.match == "template":
        return matcher.find_template(frame, offset, target.template, settings.confidence_threshold)
    if target.match == "text":
        return matcher.find_text(frame, offset, target.text, target.case_sensitive, ignore_text_line)
    return ai_matcher.find_ai(
        frame, offset, target.instruction, settings.anthropic_api_key, settings.ai_model,
        min_confidence=settings.ai_confidence_threshold,
    )
