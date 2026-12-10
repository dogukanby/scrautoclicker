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

from . import actions, ai_matcher, capture, matcher
from .config import AppConfig, Run, Target

logger = logging.getLogger("autoclicker.run_engine")


class RunEngine:
    def __init__(self, config: AppConfig, run: Run):
        self.config = config
        self.run = run
        self.running = threading.Event()
        self.running.set()  # starts active; toggle() pauses/resumes
        self._stop = threading.Event()

    def toggle(self):
        if self.running.is_set():
            self.running.clear()
            logger.info("run '%s' PAUSED", self.run.name)
        else:
            self.running.set()
            logger.info("run '%s' RESUMED", self.run.name)

    def stop(self):
        self._stop.set()
        logger.info("run '%s' STOPPING", self.run.name)

    def _wait_for_match(self, target: Target):
        settings = self.config.settings
        interval_s = (settings.ai_poll_interval_ms if target.match == "ai" else settings.poll_interval_ms) / 1000.0

        while not self._stop.is_set():
            # Checked every cycle, paused or not, so the corner also works in
            # dry-run mode (pyautogui only checks inside its own calls).
            actions.check_failsafe()
            if not self.running.is_set():
                time.sleep(0.1)
                continue

            frame, offset = capture.grab(settings.region)
            try:
                if target.match == "template":
                    result = matcher.find_template(frame, offset, target.template, settings.confidence_threshold)
                elif target.match == "text":
                    result = matcher.find_text(frame, offset, target.text, target.case_sensitive)
                else:  # "ai"
                    result = ai_matcher.find_ai(
                        frame, offset, target.instruction, settings.anthropic_api_key, settings.ai_model,
                        min_confidence=settings.ai_confidence_threshold,
                    )
            except Exception:
                logger.exception("run '%s': matcher failed for step '%s'", self.run.name, target.name)
                result = None

            if result is not None:
                return result
            time.sleep(interval_s)

        return None

    def run_loop(self):
        targets_by_name = {t.name: t for t in self.config.targets}
        steps = [targets_by_name[name] for name in self.run.steps if name in targets_by_name]
        missing = [name for name in self.run.steps if name not in targets_by_name]
        if missing:
            logger.warning("run '%s': skipping missing step target(s) %s", self.run.name, missing)
        if not steps:
            logger.error("run '%s': no valid steps to execute", self.run.name)
            return

        settings = self.config.settings
        logger.info(
            "run '%s' started (%d step(s), loop=%s%s)",
            self.run.name, len(steps), self.run.loop,
            f", {self.run.loop_count}x" if self.run.loop and self.run.loop_count else "",
        )

        iterations = 0
        try:
            while not self._stop.is_set():
                for target in steps:
                    if self._stop.is_set():
                        break
                    result = self._wait_for_match(target)
                    if result is None or self._stop.is_set():
                        break
                    logger.info("run '%s' step MATCH '%s' at (%d, %d)", self.run.name, target.name, result.x, result.y)
                    try:
                        actions.perform(target, result.x, result.y, settings.move_mouse_duration, settings.dry_run)
                    except actions.FailSafeException:
                        raise  # not an ordinary action error: abort the whole run
                    except Exception:
                        logger.exception("run '%s': action failed for step '%s'", self.run.name, target.name)

                iterations += 1
                if not self.run.loop:
                    break
                if self.run.loop_count and iterations >= self.run.loop_count:
                    break
        except actions.FailSafeException:
            logger.warning("run '%s': FAILSAFE, mouse moved to a screen corner, aborting", self.run.name)
            self.stop()
        finally:
            logger.info("run '%s' stopped", self.run.name)
