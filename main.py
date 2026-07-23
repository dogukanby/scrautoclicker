"""Entry point for the screen-reading autoclicker.

Usage:
    python main.py --config config.yaml
    python main.py --config config.yaml --dry-run     # force dry-run regardless of config
    python main.py --config config.yaml --live        # force real clicking regardless of config

Hotkeys (configurable in config.yaml under settings.toggle_hotkey / panic_hotkey):
    F6  -> pause / resume the scan loop
    F7  -> stop and exit immediately

Also: pyautogui's failsafe is on -- slam the mouse to a screen corner (0,0)
at any time to abort instantly, even if hotkeys aren't being picked up.
"""
from __future__ import annotations

import argparse
import logging
import sys

from pynput import keyboard

from autoclicker.config import load_config
from autoclicker.engine import Engine


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler("logs/autoclicker.log", encoding="utf-8"),
        ],
    )


def main():
    parser = argparse.ArgumentParser(description="AI-ish screen-reading autoclicker")
    parser.add_argument("--config", default="config.yaml", help="path to config.yaml")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="force dry-run (log matches, never click)")
    mode.add_argument("--live", action="store_true", help="force real clicking, overriding config's dry_run")
    args = parser.parse_args()

    setup_logging()
    log = logging.getLogger("autoclicker.main")

    config = load_config(args.config)
    if args.dry_run:
        config.settings.dry_run = True
    elif args.live:
        config.settings.dry_run = False

    if not config.settings.dry_run:
        log.warning(
            "LIVE MODE: this will move your mouse and click/type for real. "
            "Move the mouse to a screen corner at any time to abort (failsafe)."
        )

    engine = Engine(config)

    def on_press(key):
        try:
            name = key.char
        except AttributeError:
            name = key.name if hasattr(key, "name") else str(key)
        name = (name or "").lower()

        if name == config.settings.toggle_hotkey.lower():
            engine.toggle()
        elif name == config.settings.panic_hotkey.lower():
            engine.stop()
            return False  # stop the listener

    listener = keyboard.Listener(on_press=on_press)
    listener.start()

    log.info(
        "hotkeys: '%s' = pause/resume, '%s' = stop & exit",
        config.settings.toggle_hotkey, config.settings.panic_hotkey,
    )

    try:
        engine.run()
    finally:
        listener.stop()


if __name__ == "__main__":
    main()
