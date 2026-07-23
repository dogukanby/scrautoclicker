"""Load and validate config.yaml into plain dataclasses."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Optional

import yaml


@dataclass
class Settings:
    poll_interval_ms: int = 500
    confidence_threshold: float = 0.85
    click_cooldown_ms: int = 2000
    start_hotkey: str = "f5"
    toggle_hotkey: str = "f6"
    panic_hotkey: str = "f7"
    region: Optional[list] = None  # [x, y, w, h]
    dry_run: bool = True
    move_mouse_duration: float = 0.1
    anthropic_api_key: Optional[str] = None  # falls back to ANTHROPIC_API_KEY env var if unset
    ai_model: str = "claude-opus-4-8"
    ai_poll_interval_ms: int = 4000  # how often "ai" targets are allowed to call the API (separate from poll_interval_ms)
    ai_confidence_threshold: float = 0.6  # ai matches below this confidence (0-1) are ignored


@dataclass
class Target:
    name: str
    match: str  # "template", "text", or "ai"
    action: str  # "click", "double_click", "right_click", "type"
    template: Optional[str] = None
    text: Optional[str] = None
    instruction: Optional[str] = None  # for match="ai": plain-language description of what to find
    case_sensitive: bool = False
    button: str = "left"
    click_offset: list = field(default_factory=lambda: [0, 0])
    type_text: Optional[str] = None
    press_enter_after: bool = False
    once: bool = False
    enabled: bool = True

    def __post_init__(self):
        if self.match not in ("template", "text", "ai"):
            raise ValueError(f"target '{self.name}': match must be 'template', 'text', or 'ai', got {self.match!r}")
        if self.match == "template" and not self.template:
            raise ValueError(f"target '{self.name}': match=template requires a 'template' path")
        if self.match == "text" and not self.text:
            raise ValueError(f"target '{self.name}': match=text requires a 'text' string")
        if self.match == "ai" and not self.instruction:
            raise ValueError(f"target '{self.name}': match=ai requires an 'instruction' string")
        if self.action not in ("click", "double_click", "right_click", "type"):
            raise ValueError(f"target '{self.name}': unsupported action {self.action!r}")


@dataclass
class Run:
    name: str
    steps: list = field(default_factory=list)  # ordered list of target names, played back in sequence
    loop: bool = False
    loop_count: int = 0  # only used when loop=True; 0 = repeat forever, N = repeat N times

    def __post_init__(self):
        if not self.steps:
            raise ValueError(f"run '{self.name}': needs at least one step")


@dataclass
class AppConfig:
    settings: Settings
    targets: list
    runs: list = field(default_factory=list)


def load_config(path: str) -> AppConfig:
    if not os.path.isfile(path):
        raise FileNotFoundError(f"config file not found: {path}")

    with open(path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    settings_raw = raw.get("settings", {}) or {}
    settings = Settings(**settings_raw)

    targets_raw = raw.get("targets", []) or []
    targets = []
    for t in targets_raw:
        t = dict(t)
        if t.get("action") == "type" and "text" in t and "type_text" not in t:
            # For match=text targets, `text` means "text to find", so a `type`
            # action needs its own field to avoid clashing with the search text.
            if t.get("match") == "text":
                raise ValueError(
                    f"target '{t.get('name')}': match=text + action=type is ambiguous, "
                    "use match=template with action=type instead"
                )
            t["type_text"] = t.pop("text")
        base_dir = os.path.dirname(os.path.abspath(path))
        if t.get("template") and not os.path.isabs(t["template"]):
            t["template"] = os.path.join(base_dir, t["template"])
        targets.append(Target(**t))

    runs_raw = raw.get("runs", []) or []
    runs = [Run(**r) for r in runs_raw]

    return AppConfig(settings=settings, targets=targets, runs=runs)


def _target_to_raw(target: Target, base_dir: str) -> dict:
    raw: dict = {"name": target.name, "match": target.match, "action": target.action}

    if target.match == "template":
        template_path = target.template or ""
        if os.path.isabs(template_path):
            try:
                template_path = os.path.relpath(template_path, base_dir)
            except ValueError:
                pass  # different drive on Windows; keep the absolute path
        raw["template"] = template_path.replace(os.sep, "/")
    elif target.match == "text":
        raw["text"] = target.text
        raw["case_sensitive"] = target.case_sensitive
    else:  # "ai"
        raw["instruction"] = target.instruction

    if target.action in ("click", "double_click", "right_click"):
        raw["button"] = target.button
        if target.click_offset and list(target.click_offset) != [0, 0]:
            raw["click_offset"] = list(target.click_offset)
    elif target.action == "type":
        raw["text"] = target.type_text
        if target.press_enter_after:
            raw["press_enter_after"] = True

    if target.once:
        raw["once"] = True
    if not target.enabled:
        raw["enabled"] = False

    return raw


def _run_to_raw(run: Run) -> dict:
    raw = {"name": run.name, "steps": list(run.steps)}
    if run.loop:
        raw["loop"] = True
        if run.loop_count:
            raw["loop_count"] = run.loop_count
    return raw


def save_config(config: AppConfig, path: str) -> None:
    """Write an AppConfig back to a YAML file in the same shape load_config expects."""
    base_dir = os.path.dirname(os.path.abspath(path))
    raw = {
        "settings": asdict(config.settings),
        "targets": [_target_to_raw(t, base_dir) for t in config.targets],
        "runs": [_run_to_raw(r) for r in config.runs],
    }
    os.makedirs(base_dir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(raw, fh, sort_keys=False, allow_unicode=True)


def create_default_config(path: str) -> AppConfig:
    """Create a fresh config.yaml with no targets yet, and return it loaded."""
    config = AppConfig(settings=Settings(), targets=[], runs=[])
    save_config(config, path)
    return config
