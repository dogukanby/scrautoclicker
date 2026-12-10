"""Entry point for the screen-reading autoclicker.

Usage:
    python main.py --config config.yaml
    python main.py --config config.yaml --dry-run     # force dry-run regardless of config
    python main.py --config config.yaml --live        # force real clicking regardless of config
    python main.py --config task.yaml --timeout 30    # stop after 30 seconds
    python main.py --config task.yaml --exit-when-done --timeout 60
                                                      # exit once every once-target has fired

Hotkeys (configurable in config.yaml under settings.toggle_hotkey / panic_hotkey):
    F6  -> pause / resume the scan loop
    F7  -> stop and exit immediately

Also: pyautogui's failsafe is on -- slam the mouse to a screen corner at any
time to abort, even if hotkeys aren't being picked up.

Exit codes:
    0    finished: stopped by hotkey, all once-targets fired (--exit-when-done),
         or --timeout reached without --exit-when-done
    2    bad arguments, or the config failed to load or validate
    3    --timeout reached with --exit-when-done while once-targets were still pending
    4    aborted by the corner failsafe
    130  interrupted with Ctrl+C
"""
from __future__ import annotations

import argparse
import logging
import os
import sys

import yaml
from pynput import keyboard

from autoclicker import paths, platform_check
from autoclicker.config import load_config
from autoclicker.engine import Engine

EXIT_OK = 0
EXIT_PENDING = 3
EXIT_FAILSAFE = 4
EXIT_INTERRUPTED = 130


def setup_logging():
    # logs/ is gitignored, so a fresh clone doesn't have it -- create it, and
    # resolve it the same way the GUI does instead of relative to the cwd.
    os.makedirs(paths.logs_dir(), exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(os.path.join(paths.logs_dir(), "autoclicker.log"), encoding="utf-8"),
        ],
    )


def positive_seconds(value: str) -> float:
    seconds = float(value)
    if seconds <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return seconds


def exit_code_for(reason, exit_when_done: bool) -> int:
    if reason == "failsafe":
        return EXIT_FAILSAFE
    if reason == "interrupted":
        return EXIT_INTERRUPTED
    if reason == "timeout" and exit_when_done:
        return EXIT_PENDING
    return EXIT_OK


def main():
    parser = argparse.ArgumentParser(description="AI-ish screen-reading autoclicker")
    parser.add_argument("--config", default="config.yaml", help="path to config.yaml")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="force dry-run (log matches, never click)")
    mode.add_argument("--live", action="store_true", help="force real clicking, overriding config's dry_run")
    parser.add_argument(
        "--timeout", type=positive_seconds, metavar="SECONDS",
        help="stop after this many seconds",
    )
    parser.add_argument(
        "--exit-when-done", action="store_true",
        help="exit as soon as every enabled target has fired (all enabled targets must have once: true)",
    )
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        # TypeError covers unknown keys under settings/targets/runs.
        parser.error(f"could not load config {args.config!r}: {exc}")
    if args.dry_run:
        config.settings.dry_run = True
    elif args.live:
        config.settings.dry_run = False

    if args.exit_when_done:
        enabled = [t for t in config.targets if t.enabled]
        if not enabled:
            parser.error("--exit-when-done: the config has no enabled targets")
        not_once = [t.name for t in enabled if not t.once]
        if not_once:
            parser.error(
                "--exit-when-done needs every enabled target to have 'once: true'; "
                f"these don't: {', '.join(not_once)}"
            )

    setup_logging()
    log = logging.getLogger("autoclicker.main")
    for warning in platform_check.environment_warnings():
        log.warning(warning)

    if not config.settings.dry_run:
        log.warning(
            "LIVE MODE: this will move your mouse and click/type for real. "
            "Move the mouse to a screen corner at any time to abort (failsafe)."
        )

    engine = Engine(config, timeout_s=args.timeout, exit_when_done=args.exit_when_done)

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
        reason = engine.run()
    finally:
        listener.stop()

    pending = engine.pending_once_targets()
    code = exit_code_for(reason, args.exit_when_done)
    log.info(
        "finished: reason=%s, pending once-targets=%s, exit code %d",
        reason or "stopped", ", ".join(pending) if pending else "none", code,
    )
    sys.exit(code)


if __name__ == "__main__":
    main()
