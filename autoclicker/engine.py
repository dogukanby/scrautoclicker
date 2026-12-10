"""The main scan -> match -> act loop."""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from . import actions, ai_matcher, capture, matcher
from .config import AppConfig

logger = logging.getLogger("autoclicker.engine")


class Engine:
    """Watches every enabled target and acts on whichever matches.

    Stop reasons (``stop_reason`` after ``run()`` returns, also its return value):
      "stopped"     -- stop() was called (panic hotkey, GUI Stop button)
      "done"        -- exit_when_done=True and every once-target has fired
      "timeout"     -- timeout_s elapsed
      "failsafe"    -- the mouse was moved to a screen corner
      "interrupted" -- Ctrl+C
    """

    def __init__(self, config: AppConfig, timeout_s: Optional[float] = None, exit_when_done: bool = False):
        self.config = config
        self.timeout_s = timeout_s
        self.exit_when_done = exit_when_done
        self.running = threading.Event()
        self.running.set()  # starts active; toggle_hotkey pauses/resumes
        self._stop = threading.Event()
        self.stop_reason: Optional[str] = None
        self._last_click: dict = {}   # target name -> last time.time() it fired
        self._triggered_once: set = set()
        self._last_ai_check: dict = {}  # target name -> last time.time() an AI call was made

    def toggle(self):
        if self.running.is_set():
            self.running.clear()
            logger.info("PAUSED (press %s to resume)", self.config.settings.toggle_hotkey)
        else:
            self.running.set()
            logger.info("RESUMED")

    def stop(self, reason: str = "stopped"):
        if self.stop_reason is None:
            self.stop_reason = reason
        self._stop.set()
        logger.info("STOPPING (%s)", reason)

    def pending_once_targets(self) -> list:
        """Names of enabled once-targets that haven't fired yet."""
        return [
            t.name for t in self.config.targets
            if t.enabled and t.once and t.name not in self._triggered_once
        ]

    def _all_once_done(self) -> bool:
        enabled = [t for t in self.config.targets if t.enabled]
        return all(t.once for t in enabled) and not self.pending_once_targets()

    def _cooldown_ok(self, name: str) -> bool:
        last = self._last_click.get(name)
        if last is None:
            return True
        cooldown_s = self.config.settings.click_cooldown_ms / 1000.0
        return (time.time() - last) >= cooldown_s

    def _ai_check_due(self, name: str) -> bool:
        last = self._last_ai_check.get(name)
        if last is None:
            return True
        interval_s = self.config.settings.ai_poll_interval_ms / 1000.0
        return (time.time() - last) >= interval_s

    def _scan_once(self):
        settings = self.config.settings
        frame, offset = capture.grab(settings.region)

        for target in self.config.targets:
            if not target.enabled:
                continue
            if target.once and target.name in self._triggered_once:
                continue
            if not self._cooldown_ok(target.name):
                continue

            try:
                if target.match == "template":
                    result = matcher.find_template(frame, offset, target.template, settings.confidence_threshold)
                elif target.match == "text":
                    result = matcher.find_text(frame, offset, target.text, target.case_sensitive)
                else:  # "ai"
                    if not self._ai_check_due(target.name):
                        continue
                    self._last_ai_check[target.name] = time.time()
                    result = ai_matcher.find_ai(
                        frame, offset, target.instruction, settings.anthropic_api_key, settings.ai_model,
                        min_confidence=settings.ai_confidence_threshold,
                    )
            except Exception:
                logger.exception("matcher failed for target '%s'", target.name)
                continue

            if result is None:
                continue

            logger.info("MATCH '%s' score=%.2f at (%d, %d)", target.name, result.score, result.x, result.y)
            try:
                actions.perform(target, result.x, result.y, settings.move_mouse_duration, settings.dry_run)
            except actions.FailSafeException:
                raise  # not an ordinary action error: abort the whole loop
            except Exception:
                logger.exception("action failed for target '%s'", target.name)
                continue

            self._last_click[target.name] = time.time()
            if target.once:
                self._triggered_once.add(target.name)

    def run(self) -> Optional[str]:
        settings = self.config.settings
        interval_s = settings.poll_interval_ms / 1000.0
        deadline = time.monotonic() + self.timeout_s if self.timeout_s else None
        logger.info(
            "engine started (dry_run=%s, poll_interval=%dms, %d target(s)%s%s)",
            settings.dry_run, settings.poll_interval_ms, len(self.config.targets),
            f", timeout={self.timeout_s:g}s" if self.timeout_s else "",
            ", exit_when_done" if self.exit_when_done else "",
        )
        try:
            while not self._stop.is_set():
                # Checked every cycle, paused or not, so the corner works in
                # dry-run mode too (pyautogui only checks inside its own calls).
                actions.check_failsafe()
                if self.running.is_set():
                    self._scan_once()
                    if self.exit_when_done and self._all_once_done():
                        self.stop("done")
                        break
                if deadline is not None and time.monotonic() >= deadline:
                    self.stop("timeout")
                    break
                time.sleep(interval_s)
        except actions.FailSafeException:
            logger.warning("FAILSAFE: mouse moved to a screen corner, aborting")
            self.stop("failsafe")
        except KeyboardInterrupt:
            self.stop("interrupted")
        finally:
            logger.info("engine stopped (%s)", self.stop_reason or "stopped")
        return self.stop_reason
