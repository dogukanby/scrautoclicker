"""Command-line interface: ``scrautoclicker <command>`` (or ``python main.py``).

One-shot commands find something on screen once (optionally waiting for it),
act at most once, print exactly one JSON object on stdout and exit. Logs go to
stderr and logs/autoclicker.log, so stdout stays machine-readable for scripts
and AI agents:

    scrautoclicker locate --text "Save"
    scrautoclicker click --image ok.png --timeout 30
    scrautoclicker click --describe "the blue Submit button" --dry-run
    scrautoclicker type --image search.png --write "quarterly report" --enter
    scrautoclicker click --image coin.png --all --scales auto   # every coin, any zoom
    scrautoclicker locate --color "#d01e1e" --region 20 20 220 30
    scrautoclicker pixel 120 28 --is-not "#d01e1e" --timeout 60
    scrautoclicker key ctrl s
    scrautoclicker screenshot screen.png

``watch`` runs the config-driven engine that keeps scanning for every target
in a config.yaml (what ``python main.py --config ...`` has always done):

    scrautoclicker watch --config task.yaml --dry-run --exit-when-done --timeout 30

``run`` plays one of the config's runs (an ordered "A, then B, then C"
sequence of its targets) and, like the one-shot commands, prints one JSON
object when it ends:

    scrautoclicker run --config task.yaml --list
    scrautoclicker run farm --config task.yaml --live --loops 10 --step-timeout 30 --timeout 600

Exit codes:
    0    success (found / acted / finished)
    2    bad arguments, or the config failed to load or validate
    3    target not found before the timeout (watch: once-targets still pending;
         run: a step didn't appear before --step-timeout or --timeout)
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
from .config import AUTO_SCALES, Settings, Target, load_config, normalize_keys, parse_hex_color

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_FAILSAFE = 4
EXIT_ERROR = 5
EXIT_INTERRUPTED = 130

ONE_SHOT = ("locate", "click", "type", "screenshot", "key", "pixel")
COMMANDS = ("watch", "run") + ONE_SHOT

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


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return number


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


# ---------------------------------------------------------------- run

_RUN_EXIT_CODES = {
    "done": EXIT_OK,
    "stopped": EXIT_OK,  # stopped with the panic hotkey, like watch
    "timeout": EXIT_NOT_FOUND,
    "step_timeout": EXIT_NOT_FOUND,
    "failsafe": EXIT_FAILSAFE,
    "interrupted": EXIT_INTERRUPTED,
    "error": EXIT_ERROR,
}


def _run_json(run, target_names: set) -> dict:
    out = {"name": run.name, "steps": list(run.steps), "loop": run.loop, "loop_count": run.loop_count}
    missing = [s for s in run.steps if s not in target_names]
    if missing:
        out["missing_targets"] = missing  # `run` refuses to start this one
    return out


def _cmd_run(args, parser) -> int:
    try:
        config = load_config(args.config)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        parser.error(f"could not load config {args.config!r}: {exc}")

    target_names = {t.name for t in config.targets}
    if args.list:
        return _emit({"command": "run", "config": os.path.abspath(args.config),
                      "runs": [_run_json(r, target_names) for r in config.runs]}, EXIT_OK)

    names = [r.name for r in config.runs]
    if not args.name:
        parser.error("run: give the name of a run, or --list to see them" + (f" ({', '.join(names)})" if names else ""))
    run = next((r for r in config.runs if r.name == args.name), None)
    if run is None:
        parser.error(f"run: no run named {args.name!r} in {args.config}" + (f"; runs: {', '.join(names)}" if names else "; it has no runs"))
    missing = [s for s in run.steps if s not in target_names]
    if missing:
        parser.error(f"run {run.name!r}: these steps name targets that don't exist: {', '.join(missing)}")

    if args.dry_run:
        config.settings.dry_run = True
    elif args.live:
        config.settings.dry_run = False

    _setup_logging(sys.stderr)
    payload: dict = {"command": "run", "run": run.name, "dry_run": config.settings.dry_run, "steps": list(run.steps)}
    try:
        # pyautogui connects to the display on import: report a missing X
        # server or macOS permission as JSON, not a traceback.
        from pynput import keyboard

        from .run_engine import RunEngine
    except Exception as exc:
        log.exception("could not start")
        return _emit({**payload, "ok": False, "reason": "error", "error": f"{type(exc).__name__}: {exc}"}, EXIT_ERROR)

    engine = RunEngine(config, run, timeout_s=args.timeout, step_timeout_s=args.step_timeout,
                       loops=args.loops, stop_on_error=True)
    if engine.total_loops() == 0 and not args.timeout:
        log.warning("run '%s' loops until stopped: press %s or move the mouse into a screen corner to stop it",
                    run.name, config.settings.panic_hotkey)
    if not config.settings.dry_run:
        log.warning("LIVE MODE: this will move your mouse and click/type for real. "
                    "Move the mouse to a screen corner at any time to abort (failsafe).")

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

    listener = None
    try:
        listener = keyboard.Listener(on_press=on_press)
        listener.start()
        log.info("hotkeys: '%s' = pause/resume, '%s' = stop",
                 config.settings.toggle_hotkey, config.settings.panic_hotkey)
    except Exception:
        log.warning("could not listen for hotkeys; stop with the screen-corner failsafe or Ctrl+C", exc_info=True)

    started = time.monotonic()
    try:
        reason = engine.run_loop() or "stopped"
    finally:
        if listener is not None:
            listener.stop()

    payload.update(ok=reason == "done", reason=reason, loops_done=engine.iterations,
                   matches=engine.matches, performed=engine.performed)
    if reason != "done" and engine.step_index is not None:
        payload["stopped_at"] = {"step": engine.step_index + 1, "target": run.steps[engine.step_index]}
    if engine.error:
        payload["error"] = engine.error
    payload["elapsed_s"] = round(time.monotonic() - started, 2)
    return _emit(payload, _RUN_EXIT_CODES.get(reason, EXIT_OK))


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
        kwargs = {"match": "text", "text": args.text, "case_sensitive": args.case_sensitive, "fuzzy": args.fuzzy}
    elif args.color is not None:
        kwargs = {"match": "color", "color": args.color, "tolerance": args.tolerance, "min_area": args.min_area}
    else:
        kwargs = {"match": "ai", "instruction": args.describe}
    if args.scales is not None:
        if args.image is None:
            parser.error("--scales only applies to --image")
        kwargs["scales"] = args.scales
    if getattr(args, "all", False) and args.describe is not None:
        parser.error("--all doesn't work with --describe (it finds one thing)")
    extra = {}
    if args.command in ("click", "type"):
        extra = {"button": args.button, "click_offset": list(args.offset)}
    if args.command == "type":
        extra.update(type_text=args.write, press_enter_after=args.enter)
    try:
        return Target(name="cli", action=action, **kwargs, **extra)
    except ValueError as exc:
        parser.error(str(exc))


def _settings_from_args(args) -> Settings:
    defaults = Settings()
    return Settings(
        region=list(args.region) if args.region else None,
        confidence_threshold=args.confidence if args.confidence is not None else defaults.confidence_threshold,
        ai_model=args.model or defaults.ai_model,
        ai_confidence_threshold=args.min_confidence if args.min_confidence is not None else defaults.ai_confidence_threshold,
        move_mouse_duration=args.move_duration,
        ocr_lang=args.lang or defaults.ocr_lang,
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
        from .finder import find_targets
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
        "mode": {"template": "image", "text": "text", "ai": "describe", "color": "color"}[target.match],
        "found": False,
    }
    if acting:
        payload["dry_run"] = settings.dry_run
    if args.command == "type":
        skipped = sorted({ch for ch in (args.write or "") if ord(ch) > 127})
        if skipped:
            payload["warning"] = "non-ASCII characters are not typed: " + "".join(skipped)
            log.warning(payload["warning"])

    want_all = getattr(args, "all", False)
    # --near needs every candidate to pick the closest; otherwise one is enough.
    limit = args.max if (want_all or args.near) else 1
    started = time.monotonic()
    deadline = started + args.timeout
    checks = 0
    results = []
    try:
        while True:
            actions.check_failsafe()
            frame, offset = capture.grab(settings.region)
            checks += 1
            results = find_targets(frame, offset, target, settings, ignore_text_line=_is_own_command_line, limit=limit)
            if results or time.monotonic() + interval > deadline:
                break
            time.sleep(interval)

        payload["checks"] = checks
        if not results:
            payload.update(reason="not_found", elapsed_s=round(time.monotonic() - started, 2))
            log.info("not found after %d check(s)", checks)
            return _emit(payload, EXIT_NOT_FOUND)

        if args.near:
            nx, ny = args.near
            results.sort(key=lambda m: (m.x - nx) ** 2 + (m.y - ny) ** 2)
        if not want_all:
            results = results[:1]
        dx, dy = target.click_offset or [0, 0]

        if want_all:
            payload.update(found=True, count=len(results), matches=[_match_json(m) for m in results])
        else:
            payload.update(found=True, **_match_json(results[0]))
        for m in results:
            log.info("MATCH score=%.2f at (%d, %d)", m.score, m.x, m.y)
        if acting:
            payload.update(action=target.action, performed=0 if want_all else False)
            if not want_all:
                payload["action_at"] = [results[0].x + dx, results[0].y + dy]
            for i, m in enumerate(results):
                if i and args.between:
                    time.sleep(args.between)
                actions.check_failsafe()
                actions.perform(target, m.x, m.y, settings.move_mouse_duration, settings.dry_run)
                if not settings.dry_run:
                    payload["performed"] = payload["performed"] + 1 if want_all else True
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


def _match_json(m) -> dict:
    out = {"x": m.x, "y": m.y, "score": round(m.score, 3), "matched": m.label}
    if m.context and m.context != m.label:
        out["line"] = m.context  # the whole OCR line, to check it's the right place
    if m.scale != 1.0:
        out["scale"] = m.scale
    if m.area:
        out["area"] = m.area
    if m.fuzzy:
        out["fuzzy"] = True  # matched despite small OCR misreads: check `matched`
    return out


def _cmd_key(args, parser) -> int:
    keys = normalize_keys(args.keys if len(args.keys) > 1 else args.keys[0])
    if not keys:
        parser.error("key: give at least one key, e.g. 'e', 'space' or 'ctrl+s'")
    _setup_logging(sys.stderr)
    payload = {"command": "key", "keys": keys, "hold": args.hold, "repeat": args.repeat, "dry_run": args.dry_run}
    try:
        from . import actions
    except Exception as exc:
        log.exception("could not start")
        return _emit({**payload, "ok": False, "reason": "error", "error": f"{type(exc).__name__}: {exc}"}, EXIT_ERROR)
    unknown = actions.invalid_keys(keys)
    if unknown:
        parser.error(f"key: unknown key name(s): {', '.join(unknown)} (examples: a, 1, space, enter, esc, f5, ctrl, shift, alt, up)")
    pressed = 0
    try:
        for i in range(args.repeat):
            if i and args.interval:
                time.sleep(args.interval)
            actions.check_failsafe()
            if args.dry_run:
                log.info("[DRY RUN] would press %s", "+".join(keys))
            else:
                actions.press_keys(keys, args.hold)
                pressed += 1
        return _emit({**payload, "ok": True, "pressed": pressed}, EXIT_OK)
    except actions.FailSafeException:
        log.warning("FAILSAFE: mouse moved to a screen corner, aborting")
        return _emit({**payload, "ok": False, "reason": "failsafe", "pressed": pressed}, EXIT_FAILSAFE)
    except KeyboardInterrupt:
        return _emit({**payload, "ok": False, "reason": "interrupted", "pressed": pressed}, EXIT_INTERRUPTED)
    except Exception as exc:
        log.exception("key failed")
        return _emit({**payload, "ok": False, "reason": "error", "error": f"{type(exc).__name__}: {exc}"}, EXIT_ERROR)


def _cmd_pixel(args, parser) -> int:
    want = None
    if args.is_color or args.is_not:
        try:
            want = parse_hex_color(args.is_color or args.is_not)
        except ValueError as exc:
            parser.error(str(exc))
    _setup_logging(sys.stderr)
    payload = {"command": "pixel", "x": args.x, "y": args.y}
    try:
        from . import actions, capture
    except Exception as exc:
        log.exception("could not start")
        return _emit({**payload, "ok": False, "reason": "error", "error": f"{type(exc).__name__}: {exc}"}, EXIT_ERROR)

    started = time.monotonic()
    deadline = started + args.timeout
    checks = 0
    try:
        while True:
            actions.check_failsafe()
            frame, _ = capture.grab([args.x, args.y, 1, 1])
            checks += 1
            b, g, r = (int(v) for v in frame[0, 0][:3])
            color = f"#{r:02x}{g:02x}{b:02x}"
            if want is None:
                return _emit({**payload, "ok": True, "color": color, "rgb": [r, g, b]}, EXIT_OK)
            close = max(abs(r - want[0]), abs(g - want[1]), abs(b - want[2])) <= args.tolerance
            satisfied = close if args.is_color else not close
            if satisfied or time.monotonic() + args.interval > deadline:
                break
            time.sleep(args.interval)
        payload.update(color=color, rgb=[r, g, b], matches=close, checks=checks,
                       elapsed_s=round(time.monotonic() - started, 2))
        if satisfied:
            return _emit({**payload, "ok": True}, EXIT_OK)
        return _emit({**payload, "ok": False, "reason": "not_found"}, EXIT_NOT_FOUND)
    except actions.FailSafeException:
        log.warning("FAILSAFE: mouse moved to a screen corner, aborting")
        return _emit({**payload, "ok": False, "reason": "failsafe", "checks": checks}, EXIT_FAILSAFE)
    except KeyboardInterrupt:
        return _emit({**payload, "ok": False, "reason": "interrupted", "checks": checks}, EXIT_INTERRUPTED)
    except Exception as exc:
        log.exception("pixel failed")
        return _emit({**payload, "ok": False, "reason": "error", "error": f"{type(exc).__name__}: {exc}"}, EXIT_ERROR)


def _parse_scales(value: str):
    if value.strip().lower() == "auto":
        return list(AUTO_SCALES)
    try:
        scales = [float(v) for v in value.split(",") if v.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError("use 'auto' or numbers like 0.8,1,1.2") from None
    if not scales or any(v <= 0 for v in scales):
        raise argparse.ArgumentTypeError("scales must be positive numbers")
    return scales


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

    # run
    r = sub.add_parser("run", help="play one of the config's runs: its targets in order, optionally looping")
    r.add_argument("name", nargs="?", help="name of the run (see --list)")
    r.add_argument("--config", default="config.yaml", help="path to config.yaml")
    r.add_argument("--list", action="store_true", help="print the config's runs as JSON and exit")
    run_mode = r.add_mutually_exclusive_group()
    run_mode.add_argument("--dry-run", action="store_true", help="force dry-run (log matches, never click)")
    run_mode.add_argument("--live", action="store_true", help="force real clicking, overriding config's dry_run")
    r.add_argument("--loops", type=_non_negative_int, metavar="N",
                   help="play the sequence N times, overriding the run's loop settings (0 = until stopped)")
    r.add_argument("--timeout", type=_positive_seconds, metavar="SECONDS", help="stop the whole run after this many seconds")
    r.add_argument("--step-timeout", type=_positive_seconds, metavar="SECONDS",
                   help="stop if one step's target doesn't appear within this many seconds")

    # shared options for locate / click / type
    def add_find_options(p):
        what = p.add_mutually_exclusive_group(required=True)
        what.add_argument("--text", help="find this text with OCR (needs Tesseract)")
        what.add_argument("--image", metavar="PNG", help="find this template image (OpenCV)")
        what.add_argument("--describe", metavar="DESCRIPTION",
                          help="find what this describes with Claude vision (needs ANTHROPIC_API_KEY; costs per check)")
        what.add_argument("--color", metavar="HEX", help="find patches of this color, e.g. '#ff0000' (largest first)")
        p.add_argument("--timeout", type=_non_negative_seconds, default=0.0, metavar="SECONDS",
                       help="keep looking for up to this long (default 0: check once)")
        p.add_argument("--interval", type=_positive_seconds, metavar="SECONDS",
                       help="time between checks while waiting (default 0.5, or 4 for --describe)")
        p.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"),
                       help="only search this screen area")
        p.add_argument("--confidence", type=float, metavar="0-1", help="template match threshold (default 0.85)")
        p.add_argument("--case-sensitive", action="store_true", help="exact-case OCR matching")
        p.add_argument("--fuzzy", action="store_true",
                       help="--text: accept small OCR misreads (1 wrong letter in 5-8 letters, 2 above) if no exact match")
        p.add_argument("--lang", metavar="LANGS", help="--text: Tesseract language(s), e.g. tur+eng (default eng)")
        p.add_argument("--min-confidence", type=float, metavar="0-1",
                       help="ignore --describe matches below this confidence (default 0.6)")
        p.add_argument("--model", help="Claude model for --describe")
        p.add_argument("--scales", type=_parse_scales, metavar="LIST",
                       help="--image: template sizes to try, e.g. 0.8,1,1.2, or 'auto' (60%%-160%%)")
        p.add_argument("--tolerance", type=int, default=30, metavar="0-255",
                       help="--color: allowed difference per RGB channel (default 30)")
        p.add_argument("--min-area", type=int, default=20, metavar="PIXELS",
                       help="--color: ignore patches smaller than this (default 20)")
        p.add_argument("--near", type=int, nargs=2, metavar=("X", "Y"),
                       help="pick the match closest to this point (e.g. your character), not the best-scoring one")
        p.add_argument("--max", type=int, default=20, metavar="N", help="--all / --near: consider at most N matches (default 20)")
        p.add_argument("--move-duration", type=float, default=0.1, metavar="SECONDS", help=argparse.SUPPRESS)

    loc = sub.add_parser("locate", help="find a target and print where it is, without clicking")
    add_find_options(loc)
    loc.add_argument("--all", action="store_true", help="list every match, not just the best")

    clk = sub.add_parser("click", help="find a target and click it once")
    add_find_options(clk)
    clk.add_argument("--action", choices=("click", "double_click", "right_click"), default="click")
    clk.add_argument("--button", choices=("left", "right", "middle"), default="left")
    clk.add_argument("--offset", type=int, nargs=2, default=(0, 0), metavar=("DX", "DY"),
                     help="click this many pixels away from the match")
    clk.add_argument("--dry-run", action="store_true", help="find it and report, but don't click")
    clk.add_argument("--all", action="store_true", help="click every match (best first, or nearest first with --near)")
    clk.add_argument("--between", type=float, default=0.1, metavar="SECONDS", help="--all: pause between clicks (default 0.1)")

    typ = sub.add_parser("type", help="find a field, click it, and type text")
    add_find_options(typ)
    typ.add_argument("--write", required=True, metavar="TEXT", help="text to type (ASCII only)")
    typ.add_argument("--enter", action="store_true", help="press Enter afterwards")
    typ.add_argument("--button", choices=("left", "right", "middle"), default="left", help=argparse.SUPPRESS)
    typ.add_argument("--offset", type=int, nargs=2, default=(0, 0), metavar=("DX", "DY"),
                     help="click this many pixels away from the match before typing")
    typ.add_argument("--dry-run", action="store_true", help="find it and report, but don't click or type")

    key = sub.add_parser("key", help="press a key or a combination, e.g. 'e', 'space', 'ctrl+s' or 'ctrl s'")
    key.add_argument("keys", nargs="+", metavar="KEY", help="key name(s): letters, digits, space, enter, esc, f1-f12, up, ctrl, shift, alt, ...")
    key.add_argument("--hold", type=float, default=0.0, metavar="SECONDS", help="hold the key(s) down this long")
    key.add_argument("--repeat", type=int, default=1, metavar="N", help="press N times (default 1)")
    key.add_argument("--interval", type=float, default=0.1, metavar="SECONDS", help="pause between repeats (default 0.1)")
    key.add_argument("--dry-run", action="store_true", help="report, but don't press anything")

    pix = sub.add_parser("pixel", help="read the color at a screen point, or wait until it is (or isn't) a color")
    pix.add_argument("x", type=int)
    pix.add_argument("y", type=int)
    cond = pix.add_mutually_exclusive_group()
    cond.add_argument("--is", dest="is_color", metavar="HEX", help="succeed when the pixel is this color")
    cond.add_argument("--is-not", metavar="HEX", help="succeed when the pixel is no longer this color")
    pix.add_argument("--tolerance", type=int, default=30, metavar="0-255", help="allowed difference per RGB channel (default 30)")
    pix.add_argument("--timeout", type=_non_negative_seconds, default=0.0, metavar="SECONDS",
                     help="keep checking for up to this long (default 0: check once)")
    pix.add_argument("--interval", type=_positive_seconds, default=0.2, metavar="SECONDS", help="time between checks (default 0.2)")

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
        if args.command == "run":
            return _cmd_run(args, parser)
        if args.command == "screenshot":
            return _cmd_screenshot(args, parser)
        if args.command == "key":
            return _cmd_key(args, parser)
        if args.command == "pixel":
            return _cmd_pixel(args, parser)
        return _cmd_find(args, parser)


def entry_point() -> None:
    sys.exit(main())
