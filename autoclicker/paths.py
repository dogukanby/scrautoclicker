"""Resolves where config.yaml / templates/ / logs/ live, whether running as a
plain script from a checkout, as a frozen PyInstaller exe (which must not use
its own temp extraction directory or an arbitrary current working directory),
or as an installed package (pip/pipx/uvx), whose site-packages folder isn't a
place to write to."""
from __future__ import annotations

import os
import sys

_PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _is_source_checkout() -> bool:
    # A git checkout has main.py next to the autoclicker/ package; an
    # installed wheel doesn't.
    return os.path.isfile(os.path.join(_PACKAGE_PARENT, "main.py"))


def _user_data_dir() -> str:
    override = os.environ.get("SCRAUTOCLICKER_HOME")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        return os.path.join(base, "ScrAutoClicker")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/ScrAutoClicker")
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "scrautoclicker")


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    if os.environ.get("SCRAUTOCLICKER_HOME") or not _is_source_checkout():
        return _user_data_dir()
    return _PACKAGE_PARENT


def bundle_dir() -> str:
    """Directory holding bundled read-only resources (assets/...). When
    frozen this is PyInstaller's extraction dir, not the exe's own folder."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", app_dir())
    return _PACKAGE_PARENT


def config_path() -> str:
    return os.path.join(app_dir(), "config.yaml")


def templates_dir() -> str:
    return os.path.join(app_dir(), "templates")


def logs_dir() -> str:
    return os.path.join(app_dir(), "logs")
