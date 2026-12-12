"""One place that turns a Target into matches on a captured frame, shared by
the watch engine, the run engine, the GUI and the one-shot CLI commands."""
from __future__ import annotations

from typing import Optional

from . import ai_matcher, matcher
from .config import Settings, Target
from .matcher import MatchResult

# Upper bound for all_matches / --all, so a noisy template can't flood the
# engine with hundreds of clicks per scan.
MAX_MATCHES = 50


def crop_to_region(frame, offset, region):
    """Cut a grabbed frame down to `region` ([x, y, w, h] in screen
    coordinates). Returns (frame, offset), or (None, offset) when the region
    is outside what was captured."""
    if not region:
        return frame, offset
    left, top = offset[0], offset[1]
    scale = offset[2] if len(offset) > 2 and offset[2] else 1.0
    rx, ry, rw, rh = region
    fh, fw = frame.shape[:2]
    x0 = max(0, int(round((rx - left) * scale)))
    y0 = max(0, int(round((ry - top) * scale)))
    x1 = min(fw, int(round((rx + rw - left) * scale)))
    y1 = min(fh, int(round((ry + rh - top) * scale)))
    if x1 <= x0 or y1 <= y0:
        return None, offset
    return frame[y0:y1, x0:x1], (left + x0 / scale, top + y0 / scale, scale)


def find_targets(frame, offset, target: Target, settings: Settings, ignore_text_line=None,
                 limit: int = 1) -> list:
    """Look for `target` in `frame` (as returned by capture.grab) and return up
    to `limit` matches in screen coordinates, best first. A target's own
    `region` narrows the search. Matcher errors (missing template file,
    Tesseract not installed, API errors) propagate to the caller.
    `ignore_text_line(line)` lets text matching skip whole OCR lines."""
    if target.region:
        frame, offset = crop_to_region(frame, offset, target.region)
        if frame is None:
            return []  # the target's area is outside what was captured
    limit = max(1, min(int(limit), MAX_MATCHES))
    if target.match == "template":
        return matcher.find_template_all(
            frame, offset, target.template, settings.confidence_threshold, target.scales, max_results=limit,
        )
    if target.match == "text":
        return matcher.find_text_all(
            frame, offset, target.text, target.case_sensitive, ignore_text_line, max_results=limit,
            lang=settings.ocr_lang, fuzzy=target.fuzzy,
        )
    if target.match == "color":
        return matcher.find_color_all(
            frame, offset, target.color, target.tolerance, target.min_area, max_results=limit,
        )
    result = ai_matcher.find_ai(
        frame, offset, target.instruction, settings.anthropic_api_key, settings.ai_model,
        min_confidence=settings.ai_confidence_threshold,
    )
    return [result] if result is not None else []


def find_target(frame, offset, target: Target, settings: Settings, ignore_text_line=None) -> Optional[MatchResult]:
    """The single best match for `target`, or None."""
    found = find_targets(frame, offset, target, settings, ignore_text_line, limit=1)
    return found[0] if found else None
