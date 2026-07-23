"""Finding things on screen: OpenCV template matching + Tesseract OCR text search."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

logger = logging.getLogger("autoclicker.matcher")

# Cache loaded template images so we don't hit disk every scan cycle.
_template_cache: dict = {}


@dataclass
class MatchResult:
    x: int  # absolute screen x of the click point
    y: int  # absolute screen y of the click point
    score: float
    label: str


def _load_template(path: str) -> np.ndarray:
    if path not in _template_cache:
        img = cv2.imread(path, cv2.IMREAD_COLOR)
        if img is None:
            raise FileNotFoundError(f"could not read template image: {path}")
        _template_cache[path] = img
    return _template_cache[path]


def find_template(frame: np.ndarray, offset: tuple, template_path: str, threshold: float) -> Optional[MatchResult]:
    """Locate `template_path` inside `frame`. frame/template are BGR numpy arrays."""
    template = _load_template(template_path)
    th, tw = template.shape[:2]
    fh, fw = frame.shape[:2]
    if th > fh or tw > fw:
        return None  # template bigger than the search area/region

    result = cv2.matchTemplate(frame, template, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(result)

    if max_val < threshold:
        return None

    center_x = max_loc[0] + tw // 2
    center_y = max_loc[1] + th // 2
    return MatchResult(x=offset[0] + center_x, y=offset[1] + center_y, score=float(max_val), label=template_path)


def find_text(frame: np.ndarray, offset: tuple, text: str, case_sensitive: bool) -> Optional[MatchResult]:
    """OCR the frame and look for the first line/word whose text contains `text`.

    Checks whole OCR "lines" first (so multi-word phrases like "Sign Up" match),
    falling back to individual words.
    """
    import pytesseract  # imported lazily so template-only configs don't need Tesseract installed

    needle = text if case_sensitive else text.lower()
    data = pytesseract.image_to_data(frame, output_type=pytesseract.Output.DICT)
    n = len(data.get("text", []))

    lines: dict = {}  # (block, par, line) -> list of word indices
    for i in range(n):
        word = data["text"][i]
        if not word or not word.strip():
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(i)

    def box_union(indices):
        xs0 = [data["left"][i] for i in indices]
        ys0 = [data["top"][i] for i in indices]
        xs1 = [data["left"][i] + data["width"][i] for i in indices]
        ys1 = [data["top"][i] + data["height"][i] for i in indices]
        return min(xs0), min(ys0), max(xs1), max(ys1)

    # Pass 1: whole-line phrase match (handles multi-word targets).
    for indices in lines.values():
        line_text = " ".join(data["text"][i] for i in indices)
        haystack = line_text if case_sensitive else line_text.lower()
        if needle in haystack:
            x0, y0, x1, y1 = box_union(indices)
            return MatchResult(
                x=offset[0] + (x0 + x1) // 2,
                y=offset[1] + (y0 + y1) // 2,
                score=1.0,
                label=line_text,
            )

    # Pass 2: single-word fallback.
    for indices in lines.values():
        for i in indices:
            word = data["text"][i]
            haystack = word if case_sensitive else word.lower()
            if needle in haystack:
                x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
                conf = float(data.get("conf", ["-1"] * n)[i] or -1)
                return MatchResult(
                    x=offset[0] + x + w // 2,
                    y=offset[1] + y + h // 2,
                    score=max(conf, 0) / 100.0,
                    label=word,
                )
    return None
