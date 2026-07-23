"""Screen capture helpers built on mss (fast, cross-platform screenshots)."""
from __future__ import annotations

from typing import Optional

import mss
import numpy as np


def grab(region: Optional[list] = None) -> np.ndarray:
    """Capture the screen (or a region) and return a BGR numpy array (OpenCV-friendly).

    region: optional [x, y, width, height] in screen pixels. None = primary monitor.
    """
    with mss.mss() as sct:
        if region is None:
            monitor = sct.monitors[1]  # index 0 is "all monitors combined"
        else:
            x, y, w, h = region
            monitor = {"left": x, "top": y, "width": w, "height": h}

        shot = sct.grab(monitor)
        # mss gives BGRA; drop the alpha channel to get plain BGR for OpenCV.
        frame = np.array(shot)[:, :, :3]
        offset = (monitor["left"], monitor["top"])
        return frame, offset
