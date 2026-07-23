"""Resolves where config.yaml / templates/ / logs/ live, whether running as a
plain script or as a frozen PyInstaller exe (which must not use its own
temp extraction directory or an arbitrary current working directory)."""
from __future__ import annotations

import os
import sys


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def bundle_dir() -> str:
    """Directory holding bundled read-only resources (assets/...). When
    frozen this is PyInstaller's extraction dir, not the exe's own folder."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", app_dir())
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def config_path() -> str:
    return os.path.join(app_dir(), "config.yaml")


def templates_dir() -> str:
    return os.path.join(app_dir(), "templates")


def logs_dir() -> str:
    return os.path.join(app_dir(), "logs")
