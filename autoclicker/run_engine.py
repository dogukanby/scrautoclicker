"""Executes a Run: an ordered sequence of existing targets played back one
step at a time (wait for that step's target to match, act, move to the next
step), optionally looping the whole sequence.

This is a different mode from Engine (autoclicker/engine.py), which instead
watches every enabled target independently and reacts to whichever matches
first. A Run is for scripted "do A, then B, then C" flows.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from . import actions, capture
from .config import AppConfig, Run, Target
from .finder import MAX_MATCHES, find_targets

logger = logging.getLogger("autoclicker.run_engine")


class RunEngine:
    """Plays one Run back.

    The GUI uses the defaults: wait for each step as long as it takes, loop as
    the run is configured, keep going when a matcher errors. The CLI ``run``
    command adds limits:

      timeout_s       -- stop the whole run after this many seconds
      step_timeout_s  -- stop if one step's target doesn't appear within this long
      loops           -- play the sequence this many times instead of what the
                         run says (0 = until stopped)
      stop_on_error   -- stop on the first matcher error instead of retrying

    Stop reasons (``stop_reason`` after ``run_loop()`` returns, also its return value):
      "done"         -- every loop of the sequence finished
      "stopped"      -- stop() was called (panic hotkey, GUI Stop button)
      "timeout"      -- timeout_s elapsed
      "step_timeout" -- a step's target didn't appear within step_timeout_s
      "failsafe"     -- the mouse was moved to a screen corner
      "interrupted"  -- Ctrl+C
      "error"        -- no valid steps, or a matcher error with stop_on_error
    """

    def __init__(
        self,
        config: AppConfig,
        run: Run,
        timeout_s: Optional[float] = None,
        step_timeout_s: Optional[float] = None,
        loops: Optional[int] = None,
        stop_on_error: bool = False,
    ):
        self.config = config
        self.run = run
        self.timeout_s = timeout_s
        self.step_timeout_s = step_timeout_s
        self.loops = loops
        self.stop_on_error = stop_on_error
        self.running = threading.Event()
        self.running.set()  # starts active; toggle() pauses/resumes
        self._stop = threading.Event()
        self._deadline: Optional[float] = None

        self.stop_reason: Optional[str] = None
        self.error: Optional[str] = None
        self.iterations = 0          # completed passes through the whole sequence
        self.step_index: Optional[int] = None  # 0-based step being waited on or acted on
        self.matches = 0             # step matches acted on (or logged, in dry run)
        self.performed = 0           # real actions done (0 in dry run)

    def toggle(self):
        if self.running.is_set():
            self.running.clear()
            logger.info("run '%s' PAUSED", self.run.name)
        else:
            self.running.set()
            logger.info("run '%s' RESUMED", self.run.name)

    def stop(self, reason: str = "stopped"):
        if self.stop_reason is None:
            self.stop_reason = reason
        self._stop.set()
        logger.info("run '%s' STOPPING (%s)", self.run.name, reason)

    def total_loops(self) -> int:
        """How many times to play the sequence; 0 means until stopped."""
        if self.loops is not None:
            return self.loops
        if not self.run.loop:
            return 1
        return self.run.loop_count  # 0 = forever

    def _wait_for_match(self, target: Target):
        settings = self.config.settings
        interval_s = (settings.ai_poll_interval_ms if target.match == "ai" else settings.poll_interval_ms) / 1000.0
        step_deadline = time.monotonic() + self.step_timeout_s if self.step_timeout_s else None

        while not self._stop.is_set():
            # Checked every cycle, paused or not, so the corner also works in
            # dry-run mode (pyautogui only checks inside its own calls).
            actions.check_failsafe()
            if self.running.is_set():
                frame, offset = capture.grab(settings.region)
                try:
                    results = find_targets(frame, offset, target, settings, limit=MAX_MATCHES if target.all_matches else 1)
                except Exception as exc:
                    logger.exception("run '%s': matcher failed for step '%s'", self.run.name, target.name)
                    if self.stop_on_error:
                        self.error = f"{type(exc).__name__}: {exc}"
                        self.stop("error")
                        return None
                    results = []
                if results:
                    return results

            now = time.monotonic()
            if self._deadline is not None and now >= self._deadline:
                self.stop("timeout")
                return None
            if step_deadline is not None and now >= step_deadline:
                logger.warning("run '%s': step '%s' not found within %gs", self.run.name, target.name, self.step_timeout_s)
                self.stop("step_timeout")
                return None
            time.sleep(interval_s if self.running.is_set() else 0.1)

        return None

    def run_loop(self) -> Optional[str]:
        targets_by_name = {t.name: t for t in self.config.targets}
        steps = [targets_by_name[name] for name in self.run.steps if name in targets_by_name]
        missing = [name for name in self.run.steps if name not in targets_by_name]
        if missing:
            logger.warning("run '%s': skipping missing step target(s) %s", self.run.name, missing)
        if not steps:
            logger.error("run '%s': no valid steps to execute", self.run.name)
            self.error = "no valid steps (every step names a target that doesn't exist)"
            self.stop("error")
            return self.stop_reason

        settings = self.config.settings
        total = self.total_loops()
        self._deadline = time.monotonic() + self.timeout_s if self.timeout_s else None
        logger.info(
            "run '%s' started (%d step(s), %s%s)",
            self.run.name, len(steps),
            "loop forever" if total == 0 else f"{total} pass(es)",
            f", timeout={self.timeout_s:g}s" if self.timeout_s else "",
        )

        try:
            while not self._stop.is_set():
                for index, target in enumerate(steps):
                    if self._stop.is_set():
                        break
                    self.step_index = index
                    results = self._wait_for_match(target)
                    if not results or self._stop.is_set():
                        break
                    for result in results:
                        logger.info("run '%s' step MATCH '%s' at (%d, %d)", self.run.name, target.name, result.x, result.y)
                        try:
                            actions.perform(target, result.x, result.y, settings.move_mouse_duration, settings.dry_run)
                            self.matches += 1
                            if not settings.dry_run:
                                self.performed += 1
                        except actions.FailSafeException:
                            raise  # not an ordinary action error: abort the whole run
                        except Exception:
                            logger.exception("run '%s': action failed for step '%s'", self.run.name, target.name)
                else:
                    # The for loop wasn't broken out of: the whole sequence played.
                    self.iterations += 1
                    self.step_index = None
                    if total and self.iterations >= total:
                        self.stop("done")
                        break
                    if self._deadline is not None and time.monotonic() >= self._deadline:
                        self.stop("timeout")
                        break
        except actions.FailSafeException:
            logger.warning("run '%s': FAILSAFE, mouse moved to a screen corner, aborting", self.run.name)
            self.stop("failsafe")
        except KeyboardInterrupt:
            self.stop("interrupted")
        finally:
            logger.info(
                "run '%s' stopped (%s, %d pass(es) done)",
                self.run.name, self.stop_reason or "stopped", self.iterations,
            )
        return self.stop_reason
