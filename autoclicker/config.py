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
    ocr_lang: str = "eng"  # Tesseract language(s) for text targets, e.g. "tur+eng" if Turkish data is installed


MATCH_TYPES = ("template", "text", "ai", "color")
ACTION_TYPES = ("click", "double_click", "right_click", "type", "key")

# Sizes tried when a template target asks for "auto" scales: covers a UI or
# game zoom from roughly 60% to 160% of the size the template was cut at.
AUTO_SCALES = (0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.25, 1.4, 1.6)


def parse_hex_color(value: str) -> tuple:
    """'#ff8800', 'ff8800' or '#f80' -> (r, g, b)."""
    text = str(value).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        raise ValueError(f"not a hex color: {value!r} (use #rrggbb)")
    try:
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        raise ValueError(f"not a hex color: {value!r} (use #rrggbb)") from None


def normalize_keys(keys) -> list:
    """'ctrl+s' or ['ctrl', 's'] -> ['ctrl', 's']."""
    if isinstance(keys, str):
        keys = keys.split("+") if len(keys) > 1 else [keys]
    return [str(k).strip().lower() for k in keys if str(k).strip()]


@dataclass
class Target:
    name: str
    match: str  # "template", "text", "ai" or "color"
    action: str  # "click", "double_click", "right_click", "type" or "key"
    template: Optional[str] = None
    text: Optional[str] = None
    instruction: Optional[str] = None  # for match="ai": plain-language description of what to find
    case_sensitive: bool = False
    fuzzy: bool = False  # match=text: accept small OCR misreads ("Dosva" for "Dosya")
    button: str = "left"
    click_offset: list = field(default_factory=lambda: [0, 0])
    type_text: Optional[str] = None
    press_enter_after: bool = False
    once: bool = False
    enabled: bool = True
    scales: Optional[list] = None  # template: sizes to try, e.g. [0.8, 1.0, 1.2]; None = 1.0 only
    color: Optional[str] = None  # match=color: "#rrggbb" to look for
    tolerance: int = 30  # match=color: allowed difference per RGB channel (0-255)
    min_area: int = 20  # match=color: ignore patches smaller than this many pixels
    region: Optional[list] = None  # [x, y, width, height]: only search here (overrides settings.region)
    all_matches: bool = False  # act on every match each scan instead of only the best one
    keys: Optional[list] = None  # action=key: e.g. ["e"] or ["ctrl", "s"]
    hold: float = 0.0  # action=key: seconds to hold the key(s) down; 0 = a normal press

    def __post_init__(self):
        if self.match not in MATCH_TYPES:
            raise ValueError(
                f"target '{self.name}': match must be 'template', 'text', 'ai' or 'color', got {self.match!r}"
            )
        if self.match == "template" and not self.template:
            raise ValueError(f"target '{self.name}': match=template requires a 'template' path")
        if self.match == "text" and not self.text:
            raise ValueError(f"target '{self.name}': match=text requires a 'text' string")
        if self.match == "ai" and not self.instruction:
            raise ValueError(f"target '{self.name}': match=ai requires an 'instruction' string")
        if self.match == "color":
            if not self.color:
                raise ValueError(f"target '{self.name}': match=color requires a 'color' like '#ff0000'")
            r, g, b = parse_hex_color(self.color)
            self.color = f"#{r:02x}{g:02x}{b:02x}"
            if not 0 <= int(self.tolerance) <= 255:
                raise ValueError(f"target '{self.name}': tolerance must be between 0 and 255")
            if int(self.min_area) < 1:
                raise ValueError(f"target '{self.name}': min_area must be at least 1")
        if self.action not in ACTION_TYPES:
            raise ValueError(f"target '{self.name}': unsupported action {self.action!r}")
        if self.action == "key":
            self.keys = normalize_keys(self.keys or [])
            if not self.keys:
                raise ValueError(f"target '{self.name}': action=key requires 'keys', e.g. ['e'] or 'ctrl+s'")
            if float(self.hold) < 0:
                raise ValueError(f"target '{self.name}': hold can't be negative")
        if self.scales is not None:
            if self.scales == "auto":
                self.scales = list(AUTO_SCALES)
            try:
                self.scales = [float(s) for s in self.scales]
            except (TypeError, ValueError):
                raise ValueError(f"target '{self.name}': scales must be a list of numbers or 'auto'") from None
            if not self.scales or any(s <= 0 for s in self.scales):
                raise ValueError(f"target '{self.name}': scales must be positive numbers")
        if self.region is not None:
            if len(self.region) != 4 or int(self.region[2]) <= 0 or int(self.region[3]) <= 0:
                raise ValueError(f"target '{self.name}': region must be [x, y, width, height]")
            self.region = [int(v) for v in self.region]
        if self.all_matches and self.match == "ai":
            raise ValueError(f"target '{self.name}': all_matches isn't available for match=ai (it finds one thing)")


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
        if target.fuzzy:
            raw["fuzzy"] = True
    elif target.match == "color":
        raw["color"] = target.color
        raw["tolerance"] = int(target.tolerance)
        raw["min_area"] = int(target.min_area)
    else:  # "ai"
        raw["instruction"] = target.instruction

    if target.match == "template" and target.scales:
        raw["scales"] = [float(s) for s in target.scales]
    if target.region:
        raw["region"] = [int(v) for v in target.region]
    if target.all_matches:
        raw["all_matches"] = True

    if target.action in ("click", "double_click", "right_click"):
        raw["button"] = target.button
        if target.click_offset and list(target.click_offset) != [0, 0]:
            raw["click_offset"] = list(target.click_offset)
    elif target.action == "type":
        raw["text"] = target.type_text
        if target.press_enter_after:
            raw["press_enter_after"] = True
    elif target.action == "key":
        raw["keys"] = list(target.keys or [])
        if target.hold:
            raw["hold"] = float(target.hold)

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
