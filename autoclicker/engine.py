"""The main scan -> match -> act loop."""
from __future__ import annotations

import logging
import threading
import time

from . import actions, ai_matcher, capture, matcher
from .config import AppConfig

logger = logging.getLogger("autoclicker.engine")


class Engine:
    def __init__(self, config: AppConfig):
        self.config = config
        self.running = threading.Event()
        self.running.set()  # starts active; toggle_hotkey pauses/resumes
        self._stop = threading.Event()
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

    def stop(self):
        self._stop.set()
        logger.info("STOPPING")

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
            except Exception:
                logger.exception("action failed for target '%s'", target.name)
                continue

            self._last_click[target.name] = time.time()
            if target.once:
                self._triggered_once.add(target.name)

    def run(self):
        settings = self.config.settings
        interval_s = settings.poll_interval_ms / 1000.0
        logger.info(
            "engine started (dry_run=%s, poll_interval=%dms, %d target(s))",
            settings.dry_run, settings.poll_interval_ms, len(self.config.targets),
        )
        try:
            while not self._stop.is_set():
                if self.running.is_set():
                    self._scan_once()
                time.sleep(interval_s)
        except KeyboardInterrupt:
            pass
        finally:
            logger.info("engine stopped")
