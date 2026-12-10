"""Claude vision-based screen reading: locates a plain-language described UI
element in a screenshot via the Anthropic API, instead of a fixed template
image or exact text string.

This is the slow/expensive path (a network call per check), so the engine
only invokes it every `settings.ai_poll_interval_ms`, not every scan tick.
`anthropic` is imported lazily so template/text-only configs never need it
installed or an API key configured.
"""
from __future__ import annotations

import base64
import json
import logging
from typing import Optional

import cv2
import numpy as np

from .capture import to_screen
from .matcher import MatchResult

logger = logging.getLogger("autoclicker.ai_matcher")

_MAX_LONG_EDGE = 1280  # downscale before sending, to keep vision calls cheap and fast

_RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean"},
        "x": {"type": "integer"},
        "y": {"type": "integer"},
        "confidence": {"type": "number"},
    },
    "required": ["found", "x", "y", "confidence"],
    "additionalProperties": False,
}

_clients: dict = {}  # api_key -> anthropic.Anthropic, reused across calls


def _get_client(api_key: Optional[str]):
    import anthropic

    if api_key not in _clients:
        _clients[api_key] = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    return _clients[api_key]


def _downscale(frame: np.ndarray):
    h, w = frame.shape[:2]
    long_edge = max(h, w)
    if long_edge <= _MAX_LONG_EDGE:
        return frame, 1.0
    scale = _MAX_LONG_EDGE / long_edge
    resized = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    return resized, scale


def find_ai(
    frame: np.ndarray,
    offset: tuple,
    instruction: str,
    api_key: Optional[str],
    model: str,
    min_confidence: float = 0.0,
) -> Optional[MatchResult]:
    small, scale = _downscale(frame)
    ok, buf = cv2.imencode(".png", small)
    if not ok:
        raise RuntimeError("failed to encode screenshot for the AI matcher")
    image_b64 = base64.standard_b64encode(buf.tobytes()).decode("utf-8")
    h, w = small.shape[:2]

    client = _get_client(api_key)
    response = client.messages.create(
        model=model,
        max_tokens=512,
        system=(
            "You locate a single described UI element in a screenshot. "
            f"The image is exactly {w}x{h} pixels, origin (0,0) at the top-left. "
            "Return the pixel coordinates of the CENTER of the element, if present. "
            "If it is not visible on screen, set found to false."
        ),
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": image_b64}},
                {"type": "text", "text": f"Find: {instruction}"},
            ],
        }],
        output_config={"format": {"type": "json_schema", "schema": _RESULT_SCHEMA}},
    )

    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        return None
    data = json.loads(text)
    if not data.get("found"):
        return None

    confidence = max(0.0, min(1.0, float(data.get("confidence", 0.0))))
    if confidence < min_confidence:
        return None

    # scale is this module's downscale (sent image -> frame); to_screen then
    # maps frame pixels to screen coordinates (Retina etc.).
    x, y = to_screen(offset, data["x"] / scale, data["y"] / scale)
    return MatchResult(x=x, y=y, score=confidence, label=instruction)
