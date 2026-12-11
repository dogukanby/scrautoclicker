"""Screen capture helpers built on mss (fast, cross-platform screenshots).

Coordinates: settings.region, match results and clicks all use *screen*
coordinates, the ones pyautogui and Tk use. On most setups one screen
coordinate is one captured pixel. On macOS Retina (and other HiDPI setups
where the OS reports logical points) mss returns the image at full pixel
resolution, e.g. twice the width of the monitor in points. grab() reports
that ratio in the offset it returns, and to_screen() turns a pixel position
in the captured frame back into a screen coordinate before anything clicks.
"""
from __future__ import annotations

from typing import Optional

import mss
import numpy as np


def open_mss():
    """mss 10 renamed the entry point to mss.MSS (mss.mss still works, with a
    deprecation warning); use whichever this version has."""
    factory = getattr(mss, "MSS", None) or mss.mss
    return factory()


def grab(region: Optional[list] = None):
    """Capture the screen (or a region) and return (frame, offset).

    frame: BGR numpy array (OpenCV-friendly), at the display's full pixel resolution.
    offset: (left, top, scale) -- the screen position of the frame's top-left
        corner, and captured pixels per screen coordinate (1.0 normally, 2.0 on
        a Retina display). Pass it to to_screen() to map frame pixels back.
    region: optional [x, y, width, height] in screen coordinates. None = primary monitor.
    """
    with open_mss() as sct:
        if region is None:
            monitor = sct.monitors[1]  # index 0 is "all monitors combined"
        else:
            x, y, w, h = region
            monitor = {"left": x, "top": y, "width": w, "height": h}

        shot = sct.grab(monitor)
        # mss gives BGRA; drop the alpha channel to get plain BGR for OpenCV.
        frame = np.array(shot)[:, :, :3]
        scale = shot.width / monitor["width"] if monitor["width"] else 1.0
        offset = (monitor["left"], monitor["top"], scale)
        return frame, offset


def to_screen(offset: tuple, frame_x: float, frame_y: float):
    """Map a pixel position in a grabbed frame to a screen coordinate.

    Accepts the (left, top, scale) offset from grab(); a plain (left, top)
    pair is treated as scale 1.0.
    """
    left, top = offset[0], offset[1]
    scale = offset[2] if len(offset) > 2 and offset[2] else 1.0
    return int(round(left + frame_x / scale)), int(round(top + frame_y / scale))
