"""Finding things on screen: OpenCV template matching + Tesseract OCR text search."""
from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import unicodedata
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
    fuzzy: bool = False  # OCR matches: accepted despite small misreads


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


# OCR passes, tried in order until one finds the text:
# 1. Tesseract's normal page layout.
# 2. Sparse-text mode (psm 11): catches short, isolated UI labels ("Name",
#    "OK") that the page layout skips.
# 3. Adaptive (tiled Otsu) thresholding, Tesseract 5: the default single
#    global threshold fails on screens mixing very dark and lighter areas
#    (a dark theme next to other windows), where it can read no words at all.
#    It's a fallback rather than the first pass because on a single window or
#    a small area the global threshold reads more accurately. Older Tesseract
#    versions ignore the unknown parameter with a warning.
_OCR_PASSES = ("", "--psm 11", "--psm 3 -c thresholding_method=1")


def find_text(frame: np.ndarray, offset: tuple, text: str, case_sensitive: bool,
              ignore_line=None, lang: str = "eng", fuzzy: bool = False) -> Optional[MatchResult]:
    found = find_text_all(frame, offset, text, case_sensitive, ignore_line, max_results=1, lang=lang, fuzzy=fuzzy)
    return found[0] if found else None


# Small search areas are OCR'd at twice the size: Tesseract reads UI-sized
# text (10-14 px) much more reliably that way, and a small area stays fast.
# Full-screen frames are left alone, where doubling would cost seconds.
_UPSCALE_MAX_PIXELS = 400_000


def find_text_all(frame: np.ndarray, offset: tuple, text: str, case_sensitive: bool,
                  ignore_line=None, max_results: int = 1, lang: str = "eng", fuzzy: bool = False) -> list:
    """OCR the frame and return where `text` appears, best candidates first.

    Words are compared with accents folded away (ü→u, ş→s, ı→i), so a
    Turkish label still matches when Tesseract reads it with the English
    model. Exact matches are looked for in every OCR pass first; with
    `fuzzy`, small misreads ("Dosva", "Diizenle") are accepted after that.
    `lang` is passed to Tesseract (e.g. "tur+eng" if that language is installed).
    """
    import pytesseract  # imported lazily so template-only configs don't need Tesseract installed

    _configure_tesseract(pytesseract)
    h, w = frame.shape[:2]
    if h * w <= _UPSCALE_MAX_PIXELS:
        frame = cv2.resize(frame, (w * 2, h * 2), interpolation=cv2.INTER_CUBIC)
        scale = offset[2] if len(offset) > 2 and offset[2] else 1.0
        offset = (offset[0], offset[1], scale * 2)  # to_screen divides the doubled pixels back
    needle = _fold(text, case_sensitive)

    passes = []
    for ocr_config in _OCR_PASSES:
        data = _ocr(pytesseract, frame, ocr_config, lang)
        passes.append(data)
        found = list(_take(_iter_ocr_matches(data, offset, needle, case_sensitive, ignore_line), max_results))
        if found:
            return found
    if fuzzy:
        for data in passes:
            found = list(_take(_iter_fuzzy_matches(data, offset, needle, case_sensitive, ignore_line), max_results))
            if found:
                return found
    return []


def _ocr(pytesseract, frame, ocr_config: str, lang: str) -> dict:
    try:
        return pytesseract.image_to_data(frame, lang=lang or "eng", config=ocr_config,
                                         output_type=pytesseract.Output.DICT)
    except pytesseract.TesseractNotFoundError:
        raise RuntimeError(
            "Tesseract OCR was not found. Install it (Windows: the UB-Mannheim installer; "
            "macOS: brew install tesseract; Linux: sudo apt install tesseract-ocr), "
            "or set TESSERACT_CMD to the full path of the tesseract executable."
        ) from None
    except pytesseract.TesseractError as exc:
        if "Failed loading language" in str(exc) or "Error opening data file" in str(exc):
            raise RuntimeError(
                f"Tesseract has no data for language {lang!r}. Install that language "
                "(Windows: run the UB-Mannheim installer again and tick it under 'Additional language data'; "
                "macOS: brew install tesseract-lang; Linux: e.g. sudo apt install tesseract-ocr-tur), "
                "or use 'eng'."
            ) from None
        raise


def _take(iterable, limit: int):
    for i, item in enumerate(iterable):
        if i >= limit:
            return
        yield item


def _fold(text: str, case_sensitive: bool) -> str:
    """Compare-friendly form of a word: accents removed (ü→u, ş→s), dotless ı→i,
    lowercased unless case-sensitive."""
    text = text.replace("ı", "i").replace("İ", "I")
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    return text if case_sensitive else text.lower()


# Misreads Tesseract makes all the time on UI text, undone before fuzzy matching.
_OCR_CONFUSIONS = (("ii", "u"), ("rn", "m"), ("vv", "w"), ("0", "o"), ("|", "l"))
_EDGE_MARKS = re.compile(r"^[\W_]+|[\W_]+$")


def _unconfuse(text: str) -> str:
    # OCR often glues stray marks to a word ("_Diizenle", "—Save"): drop them first.
    text = _EDGE_MARKS.sub("", text)
    for wrong, right in _OCR_CONFUSIONS:
        text = text.replace(wrong, right)
    return text


def _edit_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def _allowed_edits(length: int) -> int:
    # Short words must match exactly: "Save"/"Same" or "Open"/"Oven" are different words.
    if length <= 4:
        return 0
    return 1 if length <= 8 else 2


def _word_end_after(spans: list, pos: int) -> int:
    """End of the word containing `pos` (so the next search starts after it)."""
    for _i, w0, w1 in spans:
        if w0 <= pos < w1:
            return w1
    return pos


def _ocr_lines(data: dict):
    """Group OCR words into lines: list of word-index lists."""
    lines: dict = {}  # (block, par, line) -> list of word indices
    for i in range(len(data.get("text", []))):
        word = data["text"][i]
        if not word or not word.strip():
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(i)
    return list(lines.values())


def _box_match(data: dict, offset: tuple, covered: list, line_text: str, score: Optional[float] = None,
               fuzzy: bool = False) -> MatchResult:
    x0 = min(data["left"][i] for i in covered)
    y0 = min(data["top"][i] for i in covered)
    x1 = max(data["left"][i] + data["width"][i] for i in covered)
    y1 = max(data["top"][i] + data["height"][i] for i in covered)
    x, y = to_screen(offset, (x0 + x1) // 2, (y0 + y1) // 2)
    if score is None:
        confs = data.get("conf", ["-1"] * len(data["text"]))
        word_confs = [max(float(confs[i] or -1), 0.0) for i in covered]
        score = sum(word_confs) / len(word_confs) / 100.0
    return MatchResult(x=x, y=y, score=score, label=" ".join(data["text"][i] for i in covered),
                       context=line_text, fuzzy=fuzzy)


def _iter_ocr_matches(data: dict, offset: tuple, needle: str, case_sensitive: bool, ignore_line=None):
    """Yield every place `needle` (already folded) appears in OCR output, as the
    centre of the words it covers.

    Words are grouped into OCR lines so a phrase spanning words ("Sign Up")
    still matches, but the click point is only the matched words' box, not
    the whole line: in a menu bar read as one line, "File Edit View", a
    search for "File" must land on File, not in the middle on Edit.
    `ignore_line(line_text)` can veto whole lines (the CLI skips its own
    command line, which is on screen in the terminal that ran it).
    """
    for indices in _ocr_lines(data):
        line_text = " ".join(data["text"][i] for i in indices)
        # Join the folded words, remembering where each one sits in the string.
        spans, parts, pos = [], [], 0
        for i in indices:
            word = _fold(data["text"][i], case_sensitive)
            spans.append((i, pos, pos + len(word)))
            parts.append(word)
            pos += len(word) + 1
        haystack = " ".join(parts)
        if needle not in haystack or (ignore_line is not None and ignore_line(line_text)):
            continue
        hit = haystack.find(needle)
        while hit >= 0:
            hit_end = hit + len(needle)
            covered = [i for i, w0, w1 in spans if w0 < hit_end and w1 > hit]
            yield _box_match(data, offset, covered, line_text)
            hit = haystack.find(needle, max(hit_end, _word_end_after(spans, hit_end)))


def _iter_fuzzy_matches(data: dict, offset: tuple, needle: str, case_sensitive: bool, ignore_line=None):
    """Like _iter_ocr_matches, for small OCR misreads: compares the search text
    with every run of the same number of words, after undoing common OCR
    confusions, allowing 1 wrong character for 5-8 letters and 2 above that.
    Best (fewest edits) first."""
    target = _unconfuse(needle)
    n_words = max(1, len(needle.split()))
    allowed = _allowed_edits(len(target.replace(" ", "")))
    if allowed == 0:
        return
    candidates = []
    for indices in _ocr_lines(data):
        line_text = " ".join(data["text"][i] for i in indices)
        if ignore_line is not None and ignore_line(line_text):
            continue
        words = [_unconfuse(_fold(data["text"][i], case_sensitive)) for i in indices]
        for start in range(0, len(indices) - n_words + 1):
            window = " ".join(words[start:start + n_words])
            distance = _edit_distance(window, target)
            if distance <= allowed:
                candidates.append((distance, indices[start:start + n_words], line_text))
    candidates.sort(key=lambda c: c[0])
    for distance, covered, line_text in candidates:
        yield _box_match(data, offset, covered, line_text,
                         score=1.0 - distance / max(len(target), 1), fuzzy=True)
