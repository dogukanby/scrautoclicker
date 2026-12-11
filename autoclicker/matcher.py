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
from .config import parse_hex_color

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
    scale: float = 1.0  # template matches: the template size that matched
    area: int = 0  # color matches: size of the patch in pixels


def _load_template(path: str):
    """Read a template once and return (bgr_image, mask_or_None).

    A PNG with transparent pixels gets a mask, so only its opaque part is
    compared: a sprite cut out of a game still matches when it walks over a
    different background. Cached by path and modification time, so a
    template re-captured under the same name is picked up without a restart.
    """
    key = (path, os.path.getmtime(path) if os.path.exists(path) else None)
    if key not in _template_cache:
        img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
        if img is None:
            raise FileNotFoundError(f"could not read template image: {path}")
        mask = None
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        elif img.shape[2] == 4:
            alpha = img[:, :, 3]
            img = np.ascontiguousarray(img[:, :, :3])
            if alpha.min() < 255:
                mask = np.where(alpha > 127, 255, 0).astype(np.uint8)
                if not mask.any():
                    raise ValueError(f"template image is fully transparent: {path}")
        _template_cache[key] = (img, mask)
    return _template_cache[key]


def _match_scores(frame: np.ndarray, templ: np.ndarray, mask) -> np.ndarray:
    if mask is None:
        scores = cv2.matchTemplate(frame, templ, cv2.TM_CCOEFF_NORMED)
    else:
        try:
            scores = cv2.matchTemplate(frame, templ, cv2.TM_CCOEFF_NORMED, mask=mask)
        except cv2.error:
            # some OpenCV builds only take a mask with TM_CCORR_NORMED
            scores = cv2.matchTemplate(frame, templ, cv2.TM_CCORR_NORMED, mask=mask)
    # Flat areas (and flat-coloured templates) give NaN/inf: treat as no match.
    return np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)


def find_template_all(frame: np.ndarray, offset: tuple, template_path: str, threshold: float,
                      scales=None, max_results: int = 1) -> list:
    """Every place `template_path` appears in `frame` with a score >= threshold,
    best first, at most `max_results`. `scales` lists template sizes to try
    (1.0 = as captured), for games and apps whose zoom or UI scale changes."""
    template, mask = _load_template(template_path)
    base_h, base_w = template.shape[:2]
    fh, fw = frame.shape[:2]

    candidates = []  # (score, left, top, width, height, scale) in frame pixels
    for scale in scales or (1.0,):
        if scale == 1.0:
            templ, tmask = template, mask
        else:
            size = (max(1, round(base_w * scale)), max(1, round(base_h * scale)))
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
            templ = cv2.resize(template, size, interpolation=interp)
            tmask = cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST) if mask is not None else None
        th, tw = templ.shape[:2]
        if th > fh or tw > fw or min(th, tw) < 4:
            continue  # bigger than the search area, or too small to mean anything

        scores = _match_scores(frame, templ, tmask)
        for _ in range(max_results):
            _, best, _, (x, y) = cv2.minMaxLoc(scores)
            if best < threshold:
                break
            candidates.append((float(best), x, y, tw, th, float(scale)))
            # blank out this peak's neighbourhood so the next one is a different object
            scores[max(0, y - th // 2): y + th // 2 + 1, max(0, x - tw // 2): x + tw // 2 + 1] = -1.0

    # The same object usually matches at several neighbouring scales: keep the best.
    candidates.sort(key=lambda c: -c[0])
    kept = []
    for cand in candidates:
        cx, cy = cand[1] + cand[3] / 2, cand[2] + cand[4] / 2
        if any(abs(cx - (k[1] + k[3] / 2)) < max(cand[3], k[3]) / 2
               and abs(cy - (k[2] + k[4] / 2)) < max(cand[4], k[4]) / 2 for k in kept):
            continue
        kept.append(cand)
        if len(kept) >= max_results:
            break

    results = []
    for score, x, y, tw, th, scale in kept:
        sx, sy = to_screen(offset, x + tw // 2, y + th // 2)
        results.append(MatchResult(x=sx, y=sy, score=score, label=template_path, scale=scale))
    return results


def find_template(frame: np.ndarray, offset: tuple, template_path: str, threshold: float,
                  scales=None) -> Optional[MatchResult]:
    """Locate `template_path` inside `frame`. frame/template are BGR numpy arrays."""
    found = find_template_all(frame, offset, template_path, threshold, scales, max_results=1)
    return found[0] if found else None


def find_color_all(frame: np.ndarray, offset: tuple, color: str, tolerance: int = 30,
                   min_area: int = 20, max_results: int = 1) -> list:
    """Patches of `color` (within `tolerance` per RGB channel) of at least
    `min_area` pixels, largest first: health bars, markers, highlighted items."""
    r, g, b = parse_hex_color(color)
    target = np.array([b, g, r], dtype=np.int16)
    lower = np.clip(target - int(tolerance), 0, 255).astype(np.uint8)
    upper = np.clip(target + int(tolerance), 0, 255).astype(np.uint8)
    mask = cv2.inRange(frame, lower, upper)
    count, _, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)

    blobs = [(int(stats[i, cv2.CC_STAT_AREA]), centroids[i]) for i in range(1, count)
             if stats[i, cv2.CC_STAT_AREA] >= min_area]
    blobs.sort(key=lambda blob: -blob[0])
    total = float(frame.shape[0] * frame.shape[1]) or 1.0
    results = []
    for area, (cx, cy) in blobs[:max_results]:
        sx, sy = to_screen(offset, cx, cy)
        results.append(MatchResult(x=sx, y=sy, score=min(1.0, area / total), label=f"#{r:02x}{g:02x}{b:02x}", area=area))
    return results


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
    found = find_text_all(frame, offset, text, case_sensitive, ignore_line, max_results=1)
    return found[0] if found else None


def find_text_all(frame: np.ndarray, offset: tuple, text: str, case_sensitive: bool,
                  ignore_line=None, max_results: int = 1) -> list:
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
        found = []
        for match in _iter_ocr_matches(data, offset, needle, case_sensitive, ignore_line):
            found.append(match)
            if len(found) >= max_results:
                break
        if found:
            return found
    return []


def _word_end_after(spans: list, pos: int) -> int:
    """End of the word containing `pos` (so the next search starts after it)."""
    for _i, w0, w1 in spans:
        if w0 <= pos < w1:
            return w1
    return pos


def _iter_ocr_matches(data: dict, offset: tuple, needle: str, case_sensitive: bool, ignore_line=None):
    """Yield every place `needle` appears in OCR output, as the centre of the words it covers.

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
        if needle not in haystack or (ignore_line is not None and ignore_line(line_text)):
            continue
        hit = haystack.find(needle)
        while hit >= 0:
            hit_end = hit + len(needle)
            covered = [i for i, w0, w1 in spans if w0 < hit_end and w1 > hit]
            x0 = min(data["left"][i] for i in covered)
            y0 = min(data["top"][i] for i in covered)
            x1 = max(data["left"][i] + data["width"][i] for i in covered)
            y1 = max(data["top"][i] + data["height"][i] for i in covered)
            x, y = to_screen(offset, (x0 + x1) // 2, (y0 + y1) // 2)
            word_confs = [max(float(confs[i] or -1), 0.0) for i in covered]
            yield MatchResult(
                x=x, y=y,
                score=sum(word_confs) / len(word_confs) / 100.0,
                label=" ".join(data["text"][i] for i in covered),
                context=line_text,
            )
            hit = haystack.find(needle, max(hit_end, _word_end_after(spans, hit_end)))
