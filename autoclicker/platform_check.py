"""Warnings about the desktop environment that would make capture or clicking
fail quietly, logged once at startup by both the CLI and the GUI."""
from __future__ import annotations

import os
import sys


def environment_warnings() -> list:
    warnings = []
    if sys.platform.startswith("linux"):
        session = os.environ.get("XDG_SESSION_TYPE", "").lower()
        if session == "wayland" or (os.environ.get("WAYLAND_DISPLAY") and session != "x11"):
            warnings.append(
                "Wayland session detected: screen capture and mouse control only work on X11. "
                "Log out and pick an Xorg/X11 session (e.g. 'Ubuntu on Xorg') at the login screen."
            )
        elif not os.environ.get("DISPLAY"):
            warnings.append("No DISPLAY set: run this inside a graphical X11 session.")
    elif sys.platform == "darwin":
        warnings.append(
            "macOS: the app running this (Terminal, iTerm, your IDE, or Python) needs Screen Recording "
            "and Accessibility permission, plus Input Monitoring for the hotkeys "
            "(System Settings > Privacy & Security). Without Screen Recording, screenshots show only "
            "the desktop wallpaper and nothing will match."
        )
    return warnings
