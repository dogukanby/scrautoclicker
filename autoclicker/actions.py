"""Executing the actual mouse/keyboard actions once something is matched."""
from __future__ import annotations

import logging
import time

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


def invalid_keys(keys) -> list:
    """The entries of `keys` pyautogui doesn't know (e.g. a typo like 'contrl')."""
    return [k for k in keys if not pyautogui.isValidKey(k)]


def press_keys(keys, hold: float = 0.0) -> None:
    """Press one key, a combination (ctrl+s) or hold keys down for `hold`
    seconds. While holding, the corner failsafe is still checked every 0.1 s,
    and the keys are always released."""
    keys = [k.lower() for k in keys]
    if hold > 0:
        for k in keys:
            pyautogui.keyDown(k)
        try:
            end = time.monotonic() + hold
            while time.monotonic() < end:
                check_failsafe()
                time.sleep(min(0.1, max(0.0, end - time.monotonic())))
        finally:
            for k in reversed(keys):
                pyautogui.keyUp(k)
    elif len(keys) == 1:
        pyautogui.press(keys[0])
    else:
        pyautogui.hotkey(*keys)


def perform(target: Target, x: int, y: int, move_duration: float, dry_run: bool) -> None:
    if target.action == "key":
        # Keys go to whatever window has focus; the match only decides *when*.
        combo = "+".join(target.keys or [])
        held = f" for {target.hold:g}s" if target.hold else ""
        if dry_run:
            logger.info("[DRY RUN] would press %s%s for target '%s' (seen at (%d, %d))", combo, held, target.name, x, y)
            return
        press_keys(target.keys or [], target.hold)
        logger.info("pressed %s%s for target '%s' (seen at (%d, %d))", combo, held, target.name, x, y)
        return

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
