"""Command-line interface: ``scrautoclicker <command>`` (or ``python main.py``).

One-shot commands find something on screen once (optionally waiting for it),
act at most once, print exactly one JSON object on stdout and exit. Logs go to
stderr and logs/autoclicker.log, so stdout stays machine-readable for scripts
and AI agents:

    scrautoclicker locate --text "Save"
    scrautoclicker click --image ok.png --timeout 30
    scrautoclicker click --describe "the blue Submit button" --dry-run
    scrautoclicker type --image search.png --write "quarterly report" --enter
    scrautoclicker screenshot screen.png

``watch`` runs the config-driven engine that keeps scanning for every target
in a config.yaml (what ``python main.py --config ...`` has always done):

    scrautoclicker watch --config task.yaml --dry-run --exit-when-done --timeout 30

Exit codes:
    0    success (found / acted / finished)
    2    bad arguments, or the config failed to load or validate
    3    target not found before the timeout (watch: once-targets still pending)
    4    aborted by the corner failsafe (mouse moved into a screen corner)
    5    runtime error, e.g. Tesseract not installed or an API error (one-shot commands)
    130  interrupted with Ctrl+C
"""
from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import sys
import time
from typing import Optional

import yaml

from . import __version__, paths, platform_check
from .config import Settings, Target, load_config

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_FAILSAFE = 4
EXIT_ERROR = 5
EXIT_INTERRUPTED = 130

ONE_SHOT = ("locate", "click", "type", "screenshot")
COMMANDS = ("watch",) + ONE_SHOT

log = logging.getLogger("autoclicker.cli")


# ---------------------------------------------------------------- helpers

def _setup_logging(stream) -> None:
    handlers = [logging.StreamHandler(stream)]
    try:
        # logs/ is gitignored, so a fresh clone doesn't have it; installed
        # copies log under the per-user data folder (see paths.app_dir).
        os.makedirs(paths.logs_dir(), exist_ok=True)
        handlers.append(logging.FileHandler(os.path.join(paths.logs_dir(), "autoclicker.log"), encoding="utf-8"))
    except OSError:
        pass  # a log file is nice to have, not a reason to fail
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )
    for warning in platform_check.environment_warnings():
        logging.getLogger("autoclicker").warning(warning)


def _positive_seconds(value: str) -> float:
    seconds = float(value)
    if seconds <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return seconds


def _non_negative_seconds(value: str) -> float:
    seconds = float(value)
    if seconds < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return seconds


# One-shot commands keep stdout for the single JSON result: anything else a
# library prints (python-xlib prints an Xauthority warning to stdout, for
# one) is sent to stderr while they run. This is the real stdout.
_RESULT_STREAM = sys.stdout


def _emit(payload: dict, code: int) -> int:
    print(json.dumps(payload, ensure_ascii=False), file=_RESULT_STREAM, flush=True)
    return code


# ---------------------------------------------------------------- watch

def _cmd_watch(args, parser) -> int:
    from pynput import keyboard  # only watch listens for hotkeys

    from .engine import Engine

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

    _setup_logging(sys.stdout)
    main_log = logging.getLogger("autoclicker.main")
    if not config.settings.dry_run:
        main_log.warning(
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
    main_log.info(
        "hotkeys: '%s' = pause/resume, '%s' = stop & exit",
        config.settings.toggle_hotkey, config.settings.panic_hotkey,
    )

    try:
        reason = engine.run()
    finally:
        listener.stop()

    pending = engine.pending_once_targets()
    if reason == "failsafe":
        code = EXIT_FAILSAFE
    elif reason == "interrupted":
        code = EXIT_INTERRUPTED
    elif reason == "timeout" and args.exit_when_done:
        code = EXIT_NOT_FOUND
    else:
        code = EXIT_OK
    main_log.info(
        "finished: reason=%s, pending once-targets=%s, exit code %d",
        reason or "stopped", ", ".join(pending) if pending else "none", code,
    )
    return code


# ---------------------------------------------------------------- one-shot

# The terminal that ran `... --text "Save"` shows that command on screen, so
# OCR would find the search word right there. Skip any OCR line that looks
# like such a command line. OCR often reads "--" as a dash character (—, –),
# hence the loose pattern.
# The dashes must follow a space or the line start, so labels like
# "Plain-text email" are still searched.
_OWN_COMMAND_LINE = re.compile(r"(?:^|\s)[-\u2010-\u2015\u2212]{1,2}text\b", re.IGNORECASE)


def _is_own_command_line(line: str) -> bool:
    return bool(_OWN_COMMAND_LINE.search(line))


def _target_from_args(args, parser) -> Target:
    if args.describe is not None and not os.environ.get("ANTHROPIC_API_KEY"):
        parser.error("--describe needs the ANTHROPIC_API_KEY environment variable (each check is a paid API call)")
    if args.command == "type":
        action = "type"
    elif args.command == "click":
        action = args.action
    else:
        action = "click"  # locate never acts; Target just needs a valid action
    if args.image is not None:
        template = os.path.abspath(args.image)
        if not os.path.isfile(template):
            parser.error(f"--image: file not found: {args.image}")
        kwargs = {"match": "template", "template": template}
    elif args.text is not None:
        kwargs = {"match": "text", "text": args.text, "case_sensitive": args.case_sensitive}
    else:
        kwargs = {"match": "ai", "instruction": args.describe}
    extra = {}
    if args.command in ("click", "type"):
        extra = {"button": args.button, "click_offset": list(args.offset)}
    if args.command == "type":
        extra.update(type_text=args.write, press_enter_after=args.enter)
    return Target(name="cli", action=action, **kwargs, **extra)


def _settings_from_args(args) -> Settings:
    defaults = Settings()
    return Settings(
        region=list(args.region) if args.region else None,
        confidence_threshold=args.confidence if args.confidence is not None else defaults.confidence_threshold,
        ai_model=args.model or defaults.ai_model,
        ai_confidence_threshold=args.min_confidence if args.min_confidence is not None else defaults.ai_confidence_threshold,
        move_mouse_duration=args.move_duration,
        dry_run=getattr(args, "dry_run", False),
    )


def _cmd_find(args, parser) -> int:
    """locate / click / type."""
    target = _target_from_args(args, parser)
    settings = _settings_from_args(args)
    _setup_logging(sys.stderr)

    try:
        # pyautogui connects to the display on import, so a missing X server
        # or macOS permission shows up here: report it as JSON, not a traceback.
        from . import actions, capture
        from .finder import find_target
    except Exception as exc:
        log.exception("could not start")
        return _emit({"command": args.command, "found": False, "reason": "error",
                      "error": f"{type(exc).__name__}: {exc}"}, EXIT_ERROR)

    interval = args.interval
    if interval is None:
        interval = settings.ai_poll_interval_ms / 1000.0 if target.match == "ai" else 0.5
    acting = args.command in ("click", "type")
    payload: dict = {
        "command": args.command,
        "mode": {"template": "image", "text": "text", "ai": "describe"}[target.match],
        "found": False,
    }
    if acting:
        payload["dry_run"] = settings.dry_run
    if args.command == "type":
        skipped = sorted({ch for ch in (args.write or "") if ord(ch) > 127})
        if skipped:
            payload["warning"] = "non-ASCII characters are not typed: " + "".join(skipped)
            log.warning(payload["warning"])

    started = time.monotonic()
    deadline = started + args.timeout
    checks = 0
    result = None
    try:
        while True:
            actions.check_failsafe()
            frame, offset = capture.grab(settings.region)
            checks += 1
            result = find_target(frame, offset, target, settings, ignore_text_line=_is_own_command_line)
            if result is not None or time.monotonic() + interval > deadline:
                break
            time.sleep(interval)

        payload["checks"] = checks
        if result is None:
            payload.update(reason="not_found", elapsed_s=round(time.monotonic() - started, 2))
            log.info("not found after %d check(s)", checks)
            return _emit(payload, EXIT_NOT_FOUND)

        payload.update(found=True, x=result.x, y=result.y, score=round(result.score, 3), matched=result.label)
        if result.context and result.context != result.label:
            payload["line"] = result.context  # the whole OCR line, to check it's the right place
        log.info("MATCH score=%.2f at (%d, %d)", result.score, result.x, result.y)
        if acting:
            dx, dy = target.click_offset or [0, 0]
            payload.update(action=target.action, action_at=[result.x + dx, result.y + dy], performed=False)
            actions.perform(target, result.x, result.y, settings.move_mouse_duration, settings.dry_run)
            payload["performed"] = not settings.dry_run
        payload["elapsed_s"] = round(time.monotonic() - started, 2)
        return _emit(payload, EXIT_OK)
    except actions.FailSafeException:
        payload.update(reason="failsafe", checks=checks, elapsed_s=round(time.monotonic() - started, 2))
        log.warning("FAILSAFE: mouse moved to a screen corner, aborting")
        return _emit(payload, EXIT_FAILSAFE)
    except KeyboardInterrupt:
        payload.update(reason="interrupted", checks=checks)
        return _emit(payload, EXIT_INTERRUPTED)
    except Exception as exc:  # matcher/action errors: report, don't retry until timeout
        log.exception("%s failed", args.command)
        payload.update(reason="error", error=f"{type(exc).__name__}: {exc}", checks=checks)
        return _emit(payload, EXIT_ERROR)


def _cmd_screenshot(args, parser) -> int:
    _setup_logging(sys.stderr)
    try:
        from PIL import Image

        from . import capture

        frame, offset = capture.grab(list(args.region) if args.region else None)
        out = os.path.abspath(args.path)
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        Image.fromarray(frame[:, :, ::-1]).save(out)  # BGR -> RGB
    except Exception as exc:
        log.exception("screenshot failed")
        return _emit({"command": "screenshot", "ok": False, "reason": "error", "error": f"{type(exc).__name__}: {exc}"}, EXIT_ERROR)
    h, w = frame.shape[:2]
    return _emit({
        "command": "screenshot", "ok": True, "path": out, "width": w, "height": h,
        "left": offset[0], "top": offset[1], "scale": offset[2],
    }, EXIT_OK)


# ---------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scrautoclicker",
        description="Find things on screen by image, OCR text or a plain-English description, and click or type.",
        epilog="Run 'scrautoclicker <command> --help' for a command's options. Exit codes: 0 ok, 2 bad args/config, "
               "3 not found, 4 corner failsafe, 5 runtime error, 130 Ctrl+C.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    # watch
    w = sub.add_parser("watch", help="keep scanning for every target in a config.yaml (the classic mode)")
    w.add_argument("--config", default="config.yaml", help="path to config.yaml")
    mode = w.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="force dry-run (log matches, never click)")
    mode.add_argument("--live", action="store_true", help="force real clicking, overriding config's dry_run")
    w.add_argument("--timeout", type=_positive_seconds, metavar="SECONDS", help="stop after this many seconds")
    w.add_argument("--exit-when-done", action="store_true",
                   help="exit as soon as every enabled target has fired (all enabled targets must have once: true)")

    # shared options for locate / click / type
    def add_find_options(p):
        what = p.add_mutually_exclusive_group(required=True)
        what.add_argument("--text", help="find this text with OCR (needs Tesseract)")
        what.add_argument("--image", metavar="PNG", help="find this template image (OpenCV)")
        what.add_argument("--describe", metavar="DESCRIPTION",
                          help="find what this describes with Claude vision (needs ANTHROPIC_API_KEY; costs per check)")
        p.add_argument("--timeout", type=_non_negative_seconds, default=0.0, metavar="SECONDS",
                       help="keep looking for up to this long (default 0: check once)")
        p.add_argument("--interval", type=_positive_seconds, metavar="SECONDS",
                       help="time between checks while waiting (default 0.5, or 4 for --describe)")
        p.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"),
                       help="only search this screen area")
        p.add_argument("--confidence", type=float, metavar="0-1", help="template match threshold (default 0.85)")
        p.add_argument("--case-sensitive", action="store_true", help="exact-case OCR matching")
        p.add_argument("--min-confidence", type=float, metavar="0-1",
                       help="ignore --describe matches below this confidence (default 0.6)")
        p.add_argument("--model", help="Claude model for --describe")
        p.add_argument("--move-duration", type=float, default=0.1, metavar="SECONDS", help=argparse.SUPPRESS)

    loc = sub.add_parser("locate", help="find a target and print where it is, without clicking")
    add_find_options(loc)

    clk = sub.add_parser("click", help="find a target and click it once")
    add_find_options(clk)
    clk.add_argument("--action", choices=("click", "double_click", "right_click"), default="click")
    clk.add_argument("--button", choices=("left", "right", "middle"), default="left")
    clk.add_argument("--offset", type=int, nargs=2, default=(0, 0), metavar=("DX", "DY"),
                     help="click this many pixels away from the match")
    clk.add_argument("--dry-run", action="store_true", help="find it and report, but don't click")

    typ = sub.add_parser("type", help="find a field, click it, and type text")
    add_find_options(typ)
    typ.add_argument("--write", required=True, metavar="TEXT", help="text to type (ASCII only)")
    typ.add_argument("--enter", action="store_true", help="press Enter afterwards")
    typ.add_argument("--button", choices=("left", "right", "middle"), default="left", help=argparse.SUPPRESS)
    typ.add_argument("--offset", type=int, nargs=2, default=(0, 0), metavar=("DX", "DY"),
                     help="click this many pixels away from the match before typing")
    typ.add_argument("--dry-run", action="store_true", help="find it and report, but don't click or type")

    shot = sub.add_parser("screenshot", help="save a screenshot (e.g. to look at the screen or cut a template)")
    shot.add_argument("path", help="where to save the PNG")
    shot.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"), help="only this screen area")
    return parser


def main(argv: Optional[list] = None, default_command: Optional[str] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version"):
        argv = ["watch"] + argv  # old style: python main.py --config x.yaml ...
    elif not argv and default_command:
        argv = [default_command]

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return EXIT_USAGE
    if args.command == "watch":
        return _cmd_watch(args, parser)
    global _RESULT_STREAM
    _RESULT_STREAM = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        if args.command == "screenshot":
            return _cmd_screenshot(args, parser)
        return _cmd_find(args, parser)


def entry_point() -> None:
    sys.exit(main())
