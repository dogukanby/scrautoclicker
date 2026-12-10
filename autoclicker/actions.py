"""Executing the actual mouse/keyboard actions once something is matched."""
from __future__ import annotations

import logging

import pyautogui

from .config import Target

logger = logging.getLogger("autoclicker.actions")

# Built-in pyautogui failsafe: slam the mouse into a screen corner (0,0) to
# raise pyautogui.FailSafeException and abort immediately. Keep this on.
pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.05  # tiny pause pyautogui inserts after every call, keeps things sane

# Re-exported so the engines can tell the failsafe apart from ordinary errors
# (it subclasses Exception, so a bare `except Exception` would swallow it).
FailSafeException = pyautogui.FailSafeException


def check_failsafe() -> None:
    """Raise FailSafeException if the mouse is parked in a screen corner.

    pyautogui only runs this check inside its own mouse/keyboard calls, so in
    dry-run mode (where none are made) the corner would otherwise do nothing.
    The engines call this once per cycle so the corner aborts in both modes.
    """
    pyautogui.failSafeCheck()


def perform(target: Target, x: int, y: int, move_duration: float, dry_run: bool) -> None:
    offset_x, offset_y = target.click_offset or [0, 0]
    x += offset_x
    y += offset_y

    if dry_run:
        logger.info("[DRY RUN] would %s target '%s' at (%d, %d)", target.action, target.name, x, y)
        return

    if target.action == "click":
        pyautogui.moveTo(x, y, duration=move_duration)
        pyautogui.click(button=target.button)
    elif target.action == "double_click":
        pyautogui.moveTo(x, y, duration=move_duration)
        pyautogui.doubleClick(button=target.button)
    elif target.action == "right_click":
        pyautogui.moveTo(x, y, duration=move_duration)
        pyautogui.click(button="right")
    elif target.action == "type":
        pyautogui.moveTo(x, y, duration=move_duration)
        pyautogui.click(button="left")
        pyautogui.typewrite(target.type_text or "", interval=0.02)
        if target.press_enter_after:
            pyautogui.press("enter")
    else:
        raise ValueError(f"unsupported action: {target.action}")

    logger.info("performed %s on target '%s' at (%d, %d)", target.action, target.name, x, y)
