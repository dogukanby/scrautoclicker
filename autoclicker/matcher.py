"""Finding things on screen: OpenCV template matching + Tesseract OCR text search."""
from __future__ import annotations

import logging
import os
import shutil
import sys
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from .capture import to_screen

logger = logging.getLogger("autoclicker.matcher")

# Cache loaded template images so we don't hit disk every scan cycle.
_template_cache: dict = {}


@dataclass
class MatchResult:
    x: int  # absolute screen x of the click point
    y: int  # absolute screen y of the click point
    score: float
    label: str
    context: str = ""  # OCR matches: the whole line the matched words are on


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

    x, y = to_screen(offset, max_loc[0] + tw // 2, max_loc[1] + th // 2)
    return MatchResult(x=x, y=y, score=float(max_val), label=template_path)


def _default_tesseract_locations() -> list:
    """Where the usual installers put tesseract when it isn't on PATH. The
    Windows installer doesn't add itself to PATH, and apps started outside a
    terminal on macOS don't see Homebrew's bin folder."""
    if sys.platform == "win32":
        candidates = [
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tesseract-OCR", "tesseract.exe"),
            os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Tesseract-OCR", "tesseract.exe"),
        ]
        if os.environ.get("LOCALAPPDATA"):  # per-user install
            candidates.append(os.path.join(os.environ["LOCALAPPDATA"], "Programs", "Tesseract-OCR", "tesseract.exe"))
        return candidates
    if sys.platform == "darwin":
        return ["/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract", "/opt/local/bin/tesseract"]
    return ["/usr/bin/tesseract", "/usr/local/bin/tesseract", "/snap/bin/tesseract"]


def find_tesseract() -> Optional[str]:
    """The tesseract binary to use: $TESSERACT_CMD if set, then `tesseract` on
    PATH, then the usual install locations. None if it isn't installed."""
    explicit = os.environ.get("TESSERACT_CMD", "").strip().strip("\"'<>").strip()
    if explicit:
        if os.path.isfile(explicit) or shutil.which(explicit):
            return explicit
        logger.warning("TESSERACT_CMD is set to %r, which doesn't exist; looking elsewhere", explicit)
    on_path = shutil.which("tesseract")
    if on_path:
        return on_path
    return next((c for c in _default_tesseract_locations() if os.path.isfile(c)), None)


_tesseract_configured = False


def _configure_tesseract(pytesseract) -> None:
    """Point pytesseract at the binary once per process. A path someone
    already set in code (pytesseract.pytesseract.tesseract_cmd) is kept."""
    global _tesseract_configured
    if _tesseract_configured:
        return
    _tesseract_configured = True
    if pytesseract.pytesseract.tesseract_cmd not in ("tesseract", "tesseract.exe") and not os.environ.get("TESSERACT_CMD"):
        return
    found = find_tesseract()
    if found:
        pytesseract.pytesseract.tesseract_cmd = found
        logger.info("using Tesseract at %s", found)


# Tesseract's default page segmentation (psm 3) expects document-like
# paragraphs and regularly skips short, isolated UI labels ("Name", "OK") on a
# busy screen. Sparse-text mode (psm 11) finds those, so it runs as a second
# pass when the first finds nothing -- matches the first pass already found
# stay exactly the same.
_OCR_PASSES = ("", "--psm 11")


def find_text(frame: np.ndarray, offset: tuple, text: str, case_sensitive: bool,
              ignore_line=None) -> Optional[MatchResult]:
    """OCR the frame and look for the first line/word whose text contains `text`.

    Checks whole OCR "lines" first (so multi-word phrases like "Sign Up" match),
    falling back to individual words.
    """
    import pytesseract  # imported lazily so template-only configs don't need Tesseract installed

    _configure_tesseract(pytesseract)
    needle = text if case_sensitive else text.lower()
    for ocr_config in _OCR_PASSES:
        try:
            data = pytesseract.image_to_data(frame, config=ocr_config, output_type=pytesseract.Output.DICT)
        except pytesseract.TesseractNotFoundError:
            raise RuntimeError(
                "Tesseract OCR was not found. Install it (Windows: the UB-Mannheim installer; "
                "macOS: brew install tesseract; Linux: sudo apt install tesseract-ocr), "
                "or set TESSERACT_CMD to the full path of the tesseract executable."
            ) from None
        result = _search_ocr_data(data, offset, needle, case_sensitive, ignore_line)
        if result is not None:
            return result
    return None


def _search_ocr_data(data: dict, offset: tuple, needle: str, case_sensitive: bool,
                     ignore_line=None) -> Optional[MatchResult]:
    """Find `needle` in OCR output and return the centre of the words it covers.

    Words are grouped into OCR lines so a phrase spanning words ("Sign Up")
    still matches, but the click point is only the matched words' box, not
    the whole line: in a menu bar read as one line, "File Edit View", a
    search for "File" must land on File, not in the middle on Edit.
    `ignore_line(line_text)` can veto whole lines (the CLI skips its own
    command line, which is on screen in the terminal that ran it).
    """
    n = len(data.get("text", []))
    confs = data.get("conf", ["-1"] * n)

    lines: dict = {}  # (block, par, line) -> list of word indices
    for i in range(n):
        word = data["text"][i]
        if not word or not word.strip():
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(i)

    for indices in lines.values():
        # Join the line's words, remembering where each one sits in the string.
        spans, parts, pos = [], [], 0
        for i in indices:
            word = data["text"][i]
            spans.append((i, pos, pos + len(word)))
            parts.append(word)
            pos += len(word) + 1
        line_text = " ".join(parts)
        haystack = line_text if case_sensitive else line_text.lower()
        hit = haystack.find(needle)
        if hit < 0 or (ignore_line is not None and ignore_line(line_text)):
            continue
        hit_end = hit + len(needle)
        covered = [i for i, w0, w1 in spans if w0 < hit_end and w1 > hit]

        x0 = min(data["left"][i] for i in covered)
        y0 = min(data["top"][i] for i in covered)
        x1 = max(data["left"][i] + data["width"][i] for i in covered)
        y1 = max(data["top"][i] + data["height"][i] for i in covered)
        x, y = to_screen(offset, (x0 + x1) // 2, (y0 + y1) // 2)
        word_confs = [max(float(confs[i] or -1), 0.0) for i in covered]
        return MatchResult(
            x=x, y=y,
            score=sum(word_confs) / len(word_confs) / 100.0,
            label=" ".join(data["text"][i] for i in covered),
            context=line_text,
        )
    return None
