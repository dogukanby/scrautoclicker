"""CustomTkinter desktop frontend for the screen-reading autoclicker.

Replaces the CLI (main.py) as the primary way most users will run this tool.
Runs the Engine in a background thread; all widget updates happen on the
main thread via a polled queue fed by a logging handler.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import Optional

import customtkinter as ctk
from PIL import Image, ImageTk
from pynput import keyboard

try:
    # pystray picks its backend at import time and raises if none works
    # (e.g. no X display on Linux). The tray is a convenience, not a
    # requirement, so the app still starts without it.
    import pystray
except Exception:  # noqa: BLE001
    pystray = None

from . import paths, platform_check, region_picker
from .ui_fonts import MONO_FONT, UI_FONT
from .config import (
    AUTO_SCALES, AppConfig, Run, Target, create_default_config, load_config, normalize_keys, parse_hex_color, save_config,
)
from .engine import Engine
from .run_engine import RunEngine

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("green")

ACTIONS_ALL = ["click", "double_click", "right_click", "type", "key"]
ACTIONS_NO_TYPE = ["click", "double_click", "right_click", "key"]
CLICK_ACTIONS = ("click", "double_click", "right_click")
BUTTONS = ["left", "right", "middle"]
AI_MODELS = ["claude-opus-4-8", "claude-sonnet-5", "claude-haiku-4-5"]

# ---------------------------------------------------------------------------
# Design system. One accent (matches the CTk "green" theme + the app icon),
# a small semantic palette, and shared type/spacing -- used everywhere below
# instead of one-off hex strings, so the whole app reads as one system.
# ---------------------------------------------------------------------------
ACCENT = "#2fa572"
ACCENT_BRIGHT = "#4fd8a0"
DANGER = "#e5484d"
DANGER_HOVER = "#c53d41"
NEUTRAL = "#3a3a3a"
NEUTRAL_HOVER = "#4a4a4a"
SURFACE = "#242424"
TEXT_MUTED = "#9a9a9a"
TEXT_FAINT = "#6b6b6b"

BADGE_COLORS = {"template": "#4d8dff", "text": "#c084fc", "ai": ACCENT, "color": "#f59e0b"}
BADGE_LABELS = {"template": "IMG", "text": "TXT", "ai": "AI", "color": "CLR"}

FONT_HEADING = (UI_FONT, 13, "bold")
FONT_NAME = (UI_FONT, 13, "bold")
FONT_BODY = (UI_FONT, 12)
FONT_SMALL = (UI_FONT, 11)
FONT_MONO = (MONO_FONT, 11)

# pystray must own the main thread on macOS, where Tk already does, so the
# tray icon is skipped there: the window just minimizes to the Dock instead.
TRAY_SUPPORTED = pystray is not None and sys.platform != "darwin"


def _tray_available() -> bool:
    """pystray's plain-X11 backend (used when AppIndicator isn't available,
    e.g. stock GNOME) needs an XEmbed system tray; without one it logs a
    "Failed to dock icon" traceback on every update. Check for the tray
    selection owner first and just skip the icon if there isn't one."""
    if not TRAY_SUPPORTED:
        return False
    if not pystray.Icon.__module__.endswith("_xorg"):
        return True
    try:
        from Xlib import X
        from Xlib import display as xdisplay

        d = xdisplay.Display()
        try:
            atom = d.intern_atom(f"_NET_SYSTEM_TRAY_S{d.get_default_screen()}")
            return d.get_selection_owner(atom) != X.NONE
        finally:
            d.close()
    except Exception:
        return False

LOG_TAG_COLORS = {
    "error": "#ff7a7a",
    "warning": "#e8b339",
    "match": ACCENT_BRIGHT,
    "state": "#7aa2f7",
    "dryrun": TEXT_MUTED,
    "default": "#d4d4d4",
}

_COORD_RE = re.compile(r"at \((\d+),\s*(\d+)\)")


def _show_coordinate_marker(root: tk.Misc, x: int, y: int):
    """A transient crosshair drawn at an absolute screen position, so a user
    can click a log line's "at (x, y)" and see exactly where a match (or a
    dry-run/performed action) landed, instead of having to picture raw
    numbers. Self-dismisses; also closable by clicking it."""
    size = 70
    marker = tk.Toplevel(root)
    marker.overrideredirect(True)
    marker.attributes("-topmost", True)
    transparent_key = "#010203"
    try:
        marker.attributes("-transparentcolor", transparent_key)
    except tk.TclError:
        pass  # -transparentcolor is Windows-only; harmless no-op elsewhere
    marker.geometry(f"{size}x{size}+{x - size // 2}+{y - size // 2}")
    canvas = tk.Canvas(marker, width=size, height=size, bg=transparent_key, highlightthickness=0)
    canvas.pack()
    pad = 8
    canvas.create_oval(pad, pad, size - pad, size - pad, outline=ACCENT_BRIGHT, width=3)
    canvas.create_line(size // 2, 4, size // 2, size - 4, fill=ACCENT_BRIGHT, width=1)
    canvas.create_line(4, size // 2, size - 4, size // 2, fill=ACCENT_BRIGHT, width=1)
    marker.bind("<Button-1>", lambda _e: marker.destroy())
    canvas.bind("<Button-1>", lambda _e: marker.destroy())
    marker.after(1600, marker.destroy)


def _classify_log_line(line: str) -> str:
    if " [ERROR]" in line or " [CRITICAL]" in line or "Traceback" in line:
        return "error"
    if " [WARNING]" in line:
        return "warning"
    if "[DRY RUN]" in line:
        return "dryrun"
    if "MATCH " in line or "performed " in line:
        return "match"
    if any(word in line for word in ("PAUSED", "RESUMED", "STOPPING", "started", "stopped")):
        return "state"
    return "default"


def _section_header(parent, text: str, row: int, pady=(18, 6)):
    """A small bold label with an accent-colored underline, used to separate
    groups of fields inside dialogs without a heavier boxed-panel look."""
    ctk.CTkLabel(parent, text=text, font=FONT_HEADING, text_color=ACCENT_BRIGHT).grid(
        row=row, column=0, padx=16, pady=pady, sticky="w"
    )
    rule = ctk.CTkFrame(parent, height=2, fg_color=NEUTRAL, corner_radius=0)
    rule.grid(row=row + 1, column=0, padx=16, pady=(0, 4), sticky="ew")


class _QueueLogHandler(logging.Handler):
    def __init__(self, log_queue: queue.Queue):
        super().__init__()
        self.log_queue = log_queue
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))

    def emit(self, record):
        try:
            self.log_queue.put_nowait(self.format(record))
        except Exception:
            pass


def _setup_logging(log_queue: queue.Queue):
    os.makedirs(paths.logs_dir(), exist_ok=True)
    handlers = [
        logging.FileHandler(os.path.join(paths.logs_dir(), "autoclicker.log"), encoding="utf-8"),
        _QueueLogHandler(log_queue),
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", handlers=handlers)


def _format_region(region) -> str:
    if not region:
        return "Whole screen"
    x, y, w, h = region
    return f"({x}, {y}) — {w}×{h}"


def _pynput_key_name(key) -> str:
    """Normalizes a pynput key event to the lowercase string form stored in
    settings.toggle_hotkey / settings.panic_hotkey -- used both when matching
    a keypress at runtime and when capturing a new hotkey in Settings, so the
    two can never fall out of sync."""
    try:
        name = key.char
    except AttributeError:
        name = getattr(key, "name", str(key))
    return (name or "").lower()


# tkinter's Tk keysym names don't always match pynput's Key.name (used at
# runtime by the global hotkey listener) -- e.g. "Escape" vs "esc", "Return"
# vs "enter". Function keys, letters, and digits already match after
# lowercasing, so only the common mismatches need an explicit mapping.
_TK_KEYSYM_TO_PYNPUT = {
    "escape": "esc",
    "return": "enter",
    "kp_enter": "enter",
    "prior": "page_up",
    "next": "page_down",
}


def _tk_keysym_to_pynput(keysym: str) -> str:
    lowered = keysym.lower()
    return _TK_KEYSYM_TO_PYNPUT.get(lowered, lowered)


ROW_HEIGHT = 64


def _make_row(parent, accent_color: str) -> tuple:
    """A card-style row with a colored accent bar down the left edge --
    used for both target and run rows so match type / state reads at a
    glance without having to parse the row's text. Height is pinned and
    propagation disabled so the card can't stretch to fill leftover
    scrollable-frame space -- CTkScrollableFrame otherwise happily hands a
    single child row far more vertical room than its content needs."""
    row = ctk.CTkFrame(parent, fg_color=SURFACE, corner_radius=8, height=ROW_HEIGHT)
    row.pack(fill="x", pady=3, padx=2)
    row.pack_propagate(False)
    accent = ctk.CTkFrame(row, width=4, fg_color=accent_color, corner_radius=0)
    accent.pack(side="left", fill="y")
    return row, accent


def _badge(parent, text: str, color: str) -> ctk.CTkLabel:
    return ctk.CTkLabel(
        parent, text=text, font=(UI_FONT, 10, "bold"), text_color="#0b0b0b",
        fg_color=color, corner_radius=5, width=34, height=18,
    )


def _empty_state(parent, glyph: str, heading: str, subtext: str):
    box = ctk.CTkFrame(parent, fg_color="transparent")
    box.pack(fill="x", pady=36)
    ctk.CTkLabel(box, text=glyph, font=(UI_FONT, 30), text_color=NEUTRAL_HOVER).pack()
    ctk.CTkLabel(box, text=heading, font=FONT_HEADING, text_color=TEXT_MUTED).pack(pady=(10, 2))
    ctk.CTkLabel(box, text=subtext, font=FONT_SMALL, text_color=TEXT_FAINT).pack()


def _tray_image() -> Image.Image:
    icon_file = os.path.join(paths.bundle_dir(), "assets", "icon.ico")
    if os.path.isfile(icon_file):
        return Image.open(icon_file).convert("RGBA")
    return Image.new("RGBA", (64, 64), (0, 255, 136, 255))


def _bring_to_front(win: ctk.CTkToplevel):
    """New CTkToplevel dialogs don't always raise/focus themselves above the
    main window on Windows -- do it explicitly, with a delayed re-raise since
    the first lift() can lose to the window manager before the window is
    fully mapped."""
    win.transient(win.master)
    win.lift()
    win.focus_force()
    win.after(60, win.lift)


def _disable_copy(entry: ctk.CTkEntry):
    """Blocks copying/cutting a sensitive entry's contents to the clipboard
    (Ctrl+C, Ctrl+X, Ctrl+Insert, and the Copy/Cut virtual events), while
    still allowing typing, editing, and pasting into it."""
    widget = entry._entry  # the underlying tk.Entry CTkEntry wraps
    for sequence in ("<<Copy>>", "<<Cut>>", "<Control-c>", "<Control-C>", "<Control-x>", "<Control-X>", "<Control-Insert>"):
        widget.bind(sequence, lambda _e: "break")


class TargetDialog(ctk.CTkToplevel):
    def __init__(self, master, match_type: str, on_save, existing: Optional[Target] = None):
        super().__init__(master)
        self.master_app = master
        self.match_type = match_type
        self.on_save = on_save
        self.existing = existing
        self.captured_image = None  # PIL.Image, set when a new template crop is taken or a file is chosen
        self._region = list(existing.region) if existing and existing.region else None

        title = {"template": "Template Target", "text": "Text Target", "ai": "AI Target", "color": "Color Target"}[match_type]
        self.title(("Edit " if existing else "Add ") + title)
        self.geometry("480x700")
        self.minsize(420, 340)

        ctk.CTkFrame(self, height=4, fg_color=BADGE_COLORS[match_type], corner_radius=0).pack(fill="x", side="top")

        # Error label + Save/Cancel are packed first (side="bottom") so they
        # always stay visible; the scrollable body takes whatever room is left.
        bottom_bar = ctk.CTkFrame(self, fg_color="transparent")
        bottom_bar.pack(side="bottom", fill="x", padx=16, pady=12)
        self.error_label = ctk.CTkLabel(bottom_bar, text="", text_color=DANGER)
        self.error_label.pack(anchor="w")
        btn_frame = ctk.CTkFrame(bottom_bar, fg_color="transparent")
        btn_frame.pack(anchor="e", pady=(8, 0))
        ctk.CTkButton(btn_frame, text="Cancel", fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER, command=self.destroy).grid(
            row=0, column=0, padx=(0, 8)
        )
        ctk.CTkButton(btn_frame, text="Save", command=self._save).grid(row=0, column=1)

        body = ctk.CTkScrollableFrame(self, label_text="")
        body.pack(side="top", fill="both", expand=True, padx=4, pady=(8, 0))

        row = 0
        pad = {"padx": 16, "pady": (10, 0)}

        ctk.CTkLabel(body, text="Name").grid(row=row, column=0, sticky="w", **pad)
        row += 1
        self.name_entry = ctk.CTkEntry(body, width=380)
        self.name_entry.grid(row=row, column=0, padx=16, pady=(2, 0))
        if existing:
            self.name_entry.insert(0, existing.name)
        row += 1

        if match_type == "template":
            ctk.CTkLabel(body, text="Reference image").grid(row=row, column=0, sticky="w", **pad)
            row += 1
            self.preview_label = ctk.CTkLabel(body, text="(no image captured yet)", width=380, height=130)
            self.preview_label.grid(row=row, column=0, padx=16, pady=(4, 0))
            row += 1
            if existing and existing.template and os.path.isfile(existing.template):
                from PIL import Image
                self._set_preview(Image.open(existing.template))
            image_buttons = ctk.CTkFrame(body, fg_color="transparent")
            image_buttons.grid(row=row, column=0, padx=16, pady=(6, 0), sticky="w")
            ctk.CTkButton(image_buttons, text="Capture Region…", command=self._capture_template).pack(side="left")
            ctk.CTkButton(image_buttons, text="Browse Image…", fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                          command=self._browse_template).pack(side="left", padx=(8, 0))
            row += 1
            ctk.CTkLabel(
                body,
                text=("Tip: for game sprites that move over a changing background, use a PNG with a "
                      "transparent background (Browse Image…). Only the visible part is compared."),
                text_color=TEXT_MUTED, font=FONT_SMALL, justify="left", anchor="w", wraplength=380,
            ).grid(row=row, column=0, padx=16, pady=(6, 0), sticky="w")
            row += 1
            self.multiscale_chk = ctk.CTkCheckBox(body, text="Also find it bigger or smaller (60%–160%, slower)")
            if existing and existing.scales:
                self.multiscale_chk.select()
            self.multiscale_chk.grid(row=row, column=0, padx=16, pady=(8, 0), sticky="w")
            row += 1

        elif match_type == "color":
            ctk.CTkLabel(body, text="Color to find").grid(row=row, column=0, sticky="w", **pad)
            row += 1
            color_row = ctk.CTkFrame(body, fg_color="transparent")
            color_row.grid(row=row, column=0, padx=16, pady=(2, 0), sticky="w")
            self.color_entry = ctk.CTkEntry(color_row, width=120, placeholder_text="#ff0000")
            self.color_entry.pack(side="left")
            self.color_entry.bind("<KeyRelease>", lambda _e: self._update_swatch())
            self.color_swatch = ctk.CTkLabel(color_row, text="", width=34, height=28, corner_radius=6, fg_color=NEUTRAL)
            self.color_swatch.pack(side="left", padx=(8, 0))
            ctk.CTkButton(color_row, text="Pick From Screen…", command=self._pick_color).pack(side="left", padx=(8, 0))
            if existing and existing.color:
                self.color_entry.insert(0, existing.color)
            row += 1
            tuning = ctk.CTkFrame(body, fg_color="transparent")
            tuning.grid(row=row, column=0, padx=16, pady=(8, 0), sticky="w")
            ctk.CTkLabel(tuning, text="Tolerance (0-255)").grid(row=0, column=0, sticky="w")
            ctk.CTkLabel(tuning, text="Smallest patch (pixels)").grid(row=0, column=1, sticky="w", padx=(16, 0))
            self.tolerance_entry = ctk.CTkEntry(tuning, width=120)
            self.tolerance_entry.grid(row=1, column=0, sticky="w")
            self.min_area_entry = ctk.CTkEntry(tuning, width=120)
            self.min_area_entry.grid(row=1, column=1, sticky="w", padx=(16, 0))
            self.tolerance_entry.insert(0, str(existing.tolerance if existing else 30))
            self.min_area_entry.insert(0, str(existing.min_area if existing else 20))
            row += 1
            ctk.CTkLabel(
                body,
                text=("Finds patches of this color, biggest first: health or mana bars, markers, "
                      "highlighted items. Use \"Where to look\" below to watch one exact spot."),
                text_color=TEXT_MUTED, font=FONT_SMALL, justify="left", anchor="w", wraplength=380,
            ).grid(row=row, column=0, padx=16, pady=(6, 0), sticky="w")
            row += 1
            self._update_swatch()

        elif match_type == "text":
            ctk.CTkLabel(body, text="Text to find on screen").grid(row=row, column=0, sticky="w", **pad)
            row += 1
            self.text_entry = ctk.CTkEntry(body, width=380)
            self.text_entry.grid(row=row, column=0, padx=16, pady=(2, 0))
            if existing:
                self.text_entry.insert(0, existing.text or "")
            row += 1
            self.case_sensitive_chk = ctk.CTkCheckBox(body, text="Case sensitive")
            if existing and existing.case_sensitive:
                self.case_sensitive_chk.select()
            self.case_sensitive_chk.grid(row=row, column=0, padx=16, pady=(8, 0), sticky="w")
            row += 1
            self.fuzzy_chk = ctk.CTkCheckBox(body, text="Tolerate small OCR misreads (e.g. \"Dosva\" for \"Dosya\")")
            if existing and existing.fuzzy:
                self.fuzzy_chk.select()
            self.fuzzy_chk.grid(row=row, column=0, padx=16, pady=(8, 0), sticky="w")
            row += 1

        else:  # "ai"
            ctk.CTkLabel(body, text="Describe what to find").grid(row=row, column=0, sticky="w", **pad)
            row += 1
            self.instruction_box = ctk.CTkTextbox(body, width=380, height=70)
            self.instruction_box.grid(row=row, column=0, padx=16, pady=(2, 0))
            if existing:
                self.instruction_box.insert("1.0", existing.instruction or "")
            row += 1
            ctk.CTkLabel(
                body,
                text=(
                    "Tips for a description that actually finds the right thing:\n"
                    "• Be specific — avoid generic phrases like \"a button\" or \"clickable text\";\n"
                    "  vague wording matches lots of things and the AI will click a different one\n"
                    "  each time.\n"
                    "• Use landmarks — say what's next to it: \"below X\", \"next to the red icon\".\n"
                    "• If it's one of several similar items (a list, sidebar, or menu), name the\n"
                    "  exact item and its neighbors, not just \"an item in the list\"."
                ),
                text_color=TEXT_MUTED, font=FONT_SMALL, justify="left", anchor="w",
            ).grid(row=row, column=0, padx=16, pady=(8, 0), sticky="w")
            row += 1
            ctk.CTkLabel(
                body,
                text=(
                    "Examples:\n"
                    "  Bad:  \"a pressable button\"\n"
                    "  Good: \"the 'DragonFable' entry in the left sidebar game list, next to a red\n"
                    "         dragon-head icon, directly below 'EpicDuel'\"\n\n"
                    "  Bad:  \"the blue button\"\n"
                    "  Good: \"the blue 'Continue' button in the bottom-right of the dialog\""
                ),
                text_color=TEXT_FAINT, font=(MONO_FONT, 10), justify="left", anchor="w",
            ).grid(row=row, column=0, padx=16, pady=(10, 0), sticky="w")
            row += 1
            ctk.CTkLabel(
                body, text="Uses the Claude API — costs a small amount per check (see Settings).",
                text_color=TEXT_MUTED, font=FONT_SMALL,
            ).grid(row=row, column=0, padx=16, pady=(10, 0), sticky="w")
            row += 1

        _section_header(body, "Where to look", row)
        row += 2
        area_row = ctk.CTkFrame(body, fg_color="transparent")
        area_row.grid(row=row, column=0, padx=16, pady=(2, 0), sticky="w")
        self.region_label = ctk.CTkLabel(area_row, text="", width=170, anchor="w")
        self.region_label.pack(side="left")
        ctk.CTkButton(area_row, text="Pick Area…", width=100, command=self._pick_area).pack(side="left", padx=(8, 0))
        ctk.CTkButton(area_row, text="Clear", width=70, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                      command=self._clear_area).pack(side="left", padx=(8, 0))
        self._update_region_label()
        row += 1
        if match_type != "ai":
            self.all_matches_chk = ctk.CTkCheckBox(body, text="Act on every match, not just the best one")
            if existing and existing.all_matches:
                self.all_matches_chk.select()
            self.all_matches_chk.grid(row=row, column=0, padx=16, pady=(8, 0), sticky="w")
            row += 1

        _section_header(body, "What to do", row)
        row += 2
        ctk.CTkLabel(body, text="Action").grid(row=row, column=0, sticky="w", **pad)
        row += 1
        action_values = ACTIONS_NO_TYPE if match_type == "text" else ACTIONS_ALL
        self.action_menu = ctk.CTkOptionMenu(body, values=action_values, command=self._on_action_change, width=200)
        self.action_menu.grid(row=row, column=0, padx=16, pady=(2, 0), sticky="w")
        if existing:
            self.action_menu.set(existing.action)
        row += 1

        self.button_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.button_frame.grid(row=row, column=0, padx=16, pady=(10, 0), sticky="w")
        ctk.CTkLabel(self.button_frame, text="Mouse button").grid(row=0, column=0, sticky="w")
        self.button_menu = ctk.CTkOptionMenu(self.button_frame, values=BUTTONS, width=200)
        self.button_menu.set(existing.button if existing else "left")
        self.button_menu.grid(row=1, column=0, pady=(2, 0), sticky="w")
        row += 1

        self.key_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.key_frame.grid(row=row, column=0, padx=16, pady=(10, 0), sticky="w")
        ctk.CTkLabel(self.key_frame, text="Key(s) to press — e.g. e, space, f5, ctrl+s").grid(row=0, column=0, sticky="w")
        self.keys_entry = ctk.CTkEntry(self.key_frame, width=380)
        self.keys_entry.grid(row=1, column=0, sticky="w", pady=(2, 0))
        if existing and existing.keys:
            self.keys_entry.insert(0, "+".join(existing.keys))
        ctk.CTkLabel(self.key_frame, text="Hold for (seconds, 0 = just press)").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.hold_entry = ctk.CTkEntry(self.key_frame, width=120)
        self.hold_entry.grid(row=3, column=0, sticky="w", pady=(2, 0))
        self.hold_entry.insert(0, f"{existing.hold:g}" if existing else "0")
        ctk.CTkLabel(
            self.key_frame, text="Keys go to the window in focus; the match decides when they're pressed.",
            text_color=TEXT_MUTED, font=FONT_SMALL, justify="left", anchor="w", wraplength=380,
        ).grid(row=4, column=0, sticky="w", pady=(6, 0))
        row += 1

        self.type_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.type_frame.grid(row=row, column=0, padx=16, pady=(6, 0), sticky="w")
        ctk.CTkLabel(self.type_frame, text="Text to type").grid(row=0, column=0, sticky="w")
        self.type_text_entry = ctk.CTkEntry(self.type_frame, width=380)
        self.type_text_entry.grid(row=1, column=0, sticky="w", pady=(2, 0))
        if existing and existing.type_text:
            self.type_text_entry.insert(0, existing.type_text)
        self.press_enter_chk = ctk.CTkCheckBox(self.type_frame, text="Press Enter after typing")
        if existing and existing.press_enter_after:
            self.press_enter_chk.select()
        self.press_enter_chk.grid(row=2, column=0, sticky="w", pady=(6, 0))
        row += 1

        self.once_chk = ctk.CTkCheckBox(body, text="Only trigger once per run")
        if existing and existing.once:
            self.once_chk.select()
        self.once_chk.grid(row=row, column=0, padx=16, pady=(10, 0), sticky="w")
        row += 1

        self._on_action_change(self.action_menu.get())
        _bring_to_front(self)

    def _on_action_change(self, action: str):
        for frame, show in ((self.type_frame, action == "type"), (self.key_frame, action == "key"),
                            (self.button_frame, action in CLICK_ACTIONS)):
            if show:
                frame.grid()
            else:
                frame.grid_remove()

    def _browse_template(self):
        path = filedialog.askopenfilename(
            parent=self, title="Choose a template image",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp"), ("All files", "*.*")],
        )
        if not path:
            return
        from PIL import Image
        try:
            image = Image.open(path)
            image.load()
        except Exception as exc:
            self.error_label.configure(text=f"Couldn't open that image: {exc}")
            return
        has_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
        self.captured_image = image.convert("RGBA" if has_alpha else "RGB")
        self._set_preview(self.captured_image)

    def _pick_color(self):
        self.withdraw()
        try:
            box = region_picker.pick_region(self.master_app)
        finally:
            self.deiconify()
        if box is None:
            return
        import numpy as np
        pixels = np.asarray(box[4].convert("RGB")).reshape(-1, 3)
        r, g, b = (int(v) for v in np.median(pixels, axis=0))
        self.color_entry.delete(0, "end")
        self.color_entry.insert(0, f"#{r:02x}{g:02x}{b:02x}")
        self._update_swatch()

    def _update_swatch(self):
        try:
            r, g, b = parse_hex_color(self.color_entry.get())
            self.color_swatch.configure(fg_color=f"#{r:02x}{g:02x}{b:02x}")
        except ValueError:
            self.color_swatch.configure(fg_color=NEUTRAL)

    def _pick_area(self):
        self.withdraw()
        try:
            box = region_picker.pick_region(self.master_app)
        finally:
            self.deiconify()
        if box is None:
            return
        self._region = [int(v) for v in box[:4]]
        self._update_region_label()

    def _clear_area(self):
        self._region = None
        self._update_region_label()

    def _update_region_label(self):
        if self._region:
            x, y, w, h = self._region
            self.region_label.configure(text=f"Area {w}×{h} at ({x}, {y})")
        else:
            self.region_label.configure(text="Whole screen (or Settings area)")

    def _set_preview(self, image):
        w, h = image.size
        scale = min(1.0, 240 / w)
        thumb = (max(1, int(w * scale)), max(1, int(h * scale)))
        ctk_img = ctk.CTkImage(light_image=image, dark_image=image, size=thumb)
        self.preview_label.configure(image=ctk_img, text="")
        self.preview_label.image = ctk_img

    def _capture_template(self):
        self.withdraw()
        try:
            box = region_picker.pick_region(self.master_app)
        finally:
            self.deiconify()
        if box is None:
            return
        _, _, _, _, cropped = box
        self.captured_image = cropped
        self._set_preview(cropped)

    def _save(self):
        name = self.name_entry.get().strip()
        if not name:
            self.error_label.configure(text="Name is required.")
            return
        action = self.action_menu.get()
        button = self.button_menu.get()
        once = bool(self.once_chk.get())

        kwargs = dict(name=name, match=self.match_type, action=action, button=button, once=once, region=self._region)
        if self.match_type != "ai":
            kwargs["all_matches"] = bool(self.all_matches_chk.get())

        if self.match_type == "template":
            template_path = self.existing.template if self.existing else None
            if self.captured_image is not None:
                safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in name) or "target"
                os.makedirs(paths.templates_dir(), exist_ok=True)
                template_path = os.path.join(paths.templates_dir(), f"{safe_name}.png")
                self.captured_image.save(template_path)
            if not template_path:
                self.error_label.configure(text="Capture a reference image first.")
                return
            kwargs["template"] = template_path
            if self.multiscale_chk.get():
                kwargs["scales"] = list(AUTO_SCALES)

        elif self.match_type == "color":
            try:
                kwargs["color"] = self.color_entry.get().strip()
                kwargs["tolerance"] = int(self.tolerance_entry.get().strip() or 30)
                kwargs["min_area"] = int(self.min_area_entry.get().strip() or 20)
            except ValueError:
                self.error_label.configure(text="Tolerance and smallest patch must be whole numbers.")
                return

        elif self.match_type == "text":
            text = self.text_entry.get().strip()
            if not text:
                self.error_label.configure(text="Enter the text to find.")
                return
            kwargs["text"] = text
            kwargs["case_sensitive"] = bool(self.case_sensitive_chk.get())
            kwargs["fuzzy"] = bool(self.fuzzy_chk.get())

        else:  # "ai"
            instruction = self.instruction_box.get("1.0", "end").strip()
            if not instruction:
                self.error_label.configure(text="Describe what the AI should look for.")
                return
            kwargs["instruction"] = instruction

        if action == "type":
            kwargs["type_text"] = self.type_text_entry.get()
            kwargs["press_enter_after"] = bool(self.press_enter_chk.get())
        elif action == "key":
            keys = normalize_keys(self.keys_entry.get())
            from . import actions
            unknown = actions.invalid_keys(keys)
            if not keys or unknown:
                self.error_label.configure(
                    text=f"Unknown key: {', '.join(unknown)}" if unknown else "Enter the key(s) to press, e.g. e or ctrl+s."
                )
                return
            kwargs["keys"] = keys
            try:
                kwargs["hold"] = float(self.hold_entry.get().strip() or 0)
            except ValueError:
                self.error_label.configure(text="Hold must be a number of seconds.")
                return

        try:
            target = Target(**kwargs)
        except ValueError as exc:
            self.error_label.configure(text=str(exc))
            return

        self.on_save(target, self.existing)
        self.destroy()


class SettingsDialog(ctk.CTkToplevel):
    def __init__(self, master, app: "ScrAutoClickerApp"):
        super().__init__(master)
        self.app = app
        settings = app.config.settings
        self.title("Settings")
        self.geometry("480x640")
        self.minsize(420, 340)
        self._staged_region = settings.region
        self._staged_start_hotkey = settings.start_hotkey
        self._staged_toggle_hotkey = settings.toggle_hotkey
        self._staged_panic_hotkey = settings.panic_hotkey

        # Save/Cancel + error label are packed first (side="bottom") so they
        # always stay visible; the scrollable body takes whatever room is left.
        bottom_bar = ctk.CTkFrame(self, fg_color="transparent")
        bottom_bar.pack(side="bottom", fill="x", padx=16, pady=12)
        self.error_label = ctk.CTkLabel(bottom_bar, text="", text_color=DANGER)
        self.error_label.pack(anchor="w")
        btn_frame = ctk.CTkFrame(bottom_bar, fg_color="transparent")
        btn_frame.pack(anchor="e", pady=(8, 0))
        ctk.CTkButton(btn_frame, text="Cancel", fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER, command=self.destroy).grid(
            row=0, column=0, padx=(0, 8)
        )
        ctk.CTkButton(btn_frame, text="Save", command=self._save).grid(row=0, column=1)

        body = ctk.CTkScrollableFrame(self, label_text="")
        body.pack(side="top", fill="both", expand=True, padx=4, pady=(8, 0))

        entries = {}

        def field(label, value, row):
            ctk.CTkLabel(body, text=label).grid(row=row, column=0, padx=16, pady=(12, 0), sticky="w")
            e = ctk.CTkEntry(body, width=380)
            e.insert(0, str(value))
            e.grid(row=row + 1, column=0, padx=16, pady=(2, 0))
            return e

        r = 0
        _section_header(body, "Detection & Timing", r, pady=(4, 6))
        r += 2
        entries["poll_interval_ms"] = field("Scan interval (ms) — how often the screen is checked", settings.poll_interval_ms, r)
        r += 2
        entries["confidence_threshold"] = field("Template match strictness (0–1, higher = stricter)", settings.confidence_threshold, r)
        r += 2
        entries["click_cooldown_ms"] = field("Click cooldown (ms) — min. time between repeat clicks on the same target", settings.click_cooldown_ms, r)
        r += 2
        entries["move_mouse_duration"] = field("Mouse glide duration (seconds)", settings.move_mouse_duration, r)
        r += 2

        _section_header(body, "Hotkeys", r)
        r += 2
        ctk.CTkLabel(body, text="Start hotkey (works even while stopped)").grid(row=r, column=0, padx=16, pady=(12, 0), sticky="w")
        r += 1
        self._build_hotkey_row(body, r, "start")
        r += 1
        ctk.CTkLabel(body, text="Pause/resume hotkey").grid(row=r, column=0, padx=16, pady=(12, 0), sticky="w")
        r += 1
        self._build_hotkey_row(body, r, "toggle")
        r += 1
        ctk.CTkLabel(body, text="Stop hotkey").grid(row=r, column=0, padx=16, pady=(12, 0), sticky="w")
        r += 1
        self._build_hotkey_row(body, r, "panic")
        r += 1

        _section_header(body, "Scan Region", r)
        r += 2
        self.region_label = ctk.CTkLabel(body, text=_format_region(settings.region), text_color=TEXT_MUTED)
        self.region_label.grid(row=r, column=0, padx=16, pady=(2, 0), sticky="w")
        r += 1
        region_btns = ctk.CTkFrame(body, fg_color="transparent")
        region_btns.grid(row=r, column=0, padx=16, pady=(4, 0), sticky="w")
        ctk.CTkButton(region_btns, text="Set Region…", command=self._set_region, width=120).grid(row=0, column=0, padx=(0, 8))
        ctk.CTkButton(region_btns, text="Use Whole Screen", fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                      command=self._clear_region, width=140).grid(row=0, column=1)
        r += 1

        _section_header(body, "Claude AI Target Settings", r)
        r += 2
        ctk.CTkLabel(body, text="Anthropic API key (from console.anthropic.com)").grid(row=r, column=0, padx=16, pady=(10, 0), sticky="w")
        r += 1
        key_frame = ctk.CTkFrame(body, fg_color="transparent")
        key_frame.grid(row=r, column=0, padx=16, pady=(2, 0), sticky="w")
        self.api_key_entry = ctk.CTkEntry(key_frame, width=300, show="*")
        self.api_key_entry.insert(0, settings.anthropic_api_key or "")
        self.api_key_entry.grid(row=0, column=0)
        _disable_copy(self.api_key_entry)
        ctk.CTkButton(key_frame, text="Show", width=60, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                      command=self._toggle_key_visibility).grid(row=0, column=1, padx=(8, 0))
        r += 1

        ctk.CTkLabel(body, text="AI model").grid(row=r, column=0, padx=16, pady=(12, 0), sticky="w")
        r += 1
        self.model_menu = ctk.CTkOptionMenu(body, values=AI_MODELS, width=260)
        self.model_menu.set(settings.ai_model if settings.ai_model in AI_MODELS else AI_MODELS[0])
        self.model_menu.grid(row=r, column=0, padx=16, pady=(2, 0), sticky="w")
        r += 1

        entries["ai_poll_interval_ms"] = field("AI check interval (ms) — lower = more responsive but costs more", settings.ai_poll_interval_ms, r)
        r += 2
        entries["ai_confidence_threshold"] = field(
            "AI minimum confidence (0–1) — matches below this are ignored", settings.ai_confidence_threshold, r
        )
        r += 2
        entries["ocr_lang"] = field(
            "OCR language(s) — e.g. eng, or tur+eng if Tesseract's Turkish data is installed", settings.ocr_lang, r
        )
        r += 2

        self.entries = entries
        _bring_to_front(self)

    def _build_hotkey_row(self, parent, row, which: str):
        attr = f"_staged_{which}_hotkey"
        current = getattr(self, attr)
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.grid(row=row, column=0, padx=16, pady=(2, 0), sticky="w")
        value_label = ctk.CTkLabel(
            frame, text=current.upper(), width=90, font=(MONO_FONT, 12, "bold"),
            text_color=ACCENT_BRIGHT, fg_color="#1a1a1a", corner_radius=6,
        )
        value_label.grid(row=0, column=0, padx=(0, 8))
        button = ctk.CTkButton(frame, text="Change…", width=90, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER)
        button.configure(command=lambda: self._start_hotkey_capture(which, value_label, button))
        button.grid(row=0, column=1)

    def _start_hotkey_capture(self, which: str, value_label: ctk.CTkLabel, button: ctk.CTkButton):
        button.configure(text="Press a key…", state="disabled")
        value_label.configure(text="…")
        attr = f"_staged_{which}_hotkey"

        def on_key(event):
            self.unbind_all("<KeyPress>")
            name = _tk_keysym_to_pynput(event.keysym)
            setattr(self, attr, name)
            value_label.configure(text=name.upper())
            button.configure(text="Change…", state="normal")
            return "break"

        self.bind_all("<KeyPress>", on_key)

    def _toggle_key_visibility(self):
        self.api_key_entry.configure(show="" if self.api_key_entry.cget("show") == "*" else "*")

    def _set_region(self):
        self.withdraw()
        try:
            box = region_picker.pick_region(self.app)
        finally:
            self.deiconify()
        if box is None:
            return
        x, y, w, h, _ = box
        self._staged_region = [x, y, w, h]
        self.region_label.configure(text=_format_region(self._staged_region))

    def _clear_region(self):
        self._staged_region = None
        self.region_label.configure(text=_format_region(None))

    def _save(self):
        settings = self.app.config.settings
        try:
            poll_ms = int(self.entries["poll_interval_ms"].get())
            confidence = float(self.entries["confidence_threshold"].get())
            cooldown_ms = int(self.entries["click_cooldown_ms"].get())
            move_duration = float(self.entries["move_mouse_duration"].get())
            ai_poll_ms = max(1000, int(self.entries["ai_poll_interval_ms"].get()))
            ai_confidence = max(0.0, min(1.0, float(self.entries["ai_confidence_threshold"].get())))
            ocr_lang = self.entries["ocr_lang"].get().strip() or "eng"
        except ValueError:
            self.error_label.configure(text="Please enter valid numbers.")
            return

        settings.poll_interval_ms = poll_ms
        settings.confidence_threshold = confidence
        settings.click_cooldown_ms = cooldown_ms
        settings.move_mouse_duration = move_duration
        settings.start_hotkey = self._staged_start_hotkey
        settings.toggle_hotkey = self._staged_toggle_hotkey
        settings.panic_hotkey = self._staged_panic_hotkey
        settings.region = self._staged_region
        settings.anthropic_api_key = self.api_key_entry.get().strip() or None
        settings.ai_model = self.model_menu.get()
        settings.ai_poll_interval_ms = ai_poll_ms
        settings.ai_confidence_threshold = ai_confidence
        settings.ocr_lang = ocr_lang

        self.app.save_and_refresh()
        self.destroy()


class RunDialog(ctk.CTkToplevel):
    def __init__(self, master: "ScrAutoClickerApp", on_save, existing: Optional[Run] = None):
        super().__init__(master)
        self.on_save = on_save
        self.existing = existing
        self.staged_steps: list = list(existing.steps) if existing else []

        self.title("Edit Run" if existing else "Add Run")
        self.geometry("480x600")
        self.minsize(420, 360)

        ctk.CTkFrame(self, height=4, fg_color=ACCENT, corner_radius=0).pack(fill="x", side="top")

        bottom_bar = ctk.CTkFrame(self, fg_color="transparent")
        bottom_bar.pack(side="bottom", fill="x", padx=16, pady=12)
        self.error_label = ctk.CTkLabel(bottom_bar, text="", text_color=DANGER)
        self.error_label.pack(anchor="w")
        btn_frame = ctk.CTkFrame(bottom_bar, fg_color="transparent")
        btn_frame.pack(anchor="e", pady=(8, 0))
        ctk.CTkButton(btn_frame, text="Cancel", fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER, command=self.destroy).grid(
            row=0, column=0, padx=(0, 8)
        )
        ctk.CTkButton(btn_frame, text="Save", command=self._save).grid(row=0, column=1)

        body = ctk.CTkScrollableFrame(self, label_text="")
        body.pack(side="top", fill="both", expand=True, padx=4, pady=(8, 0))

        pad = {"padx": 16, "pady": (10, 0)}
        ctk.CTkLabel(body, text="Name").grid(row=0, column=0, sticky="w", **pad)
        self.name_entry = ctk.CTkEntry(body, width=380)
        self.name_entry.grid(row=1, column=0, padx=16, pady=(2, 0))
        if existing:
            self.name_entry.insert(0, existing.name)

        _section_header(body, "Steps", 2)
        ctk.CTkLabel(
            body, text="Played back in this order, one at a time.", font=FONT_SMALL, text_color=TEXT_MUTED,
        ).grid(row=4, column=0, sticky="w", padx=16)

        add_row = ctk.CTkFrame(body, fg_color="transparent")
        add_row.grid(row=5, column=0, padx=16, pady=(8, 0), sticky="w")
        target_names = [t.name for t in master.config.targets] or ["(no targets)"]
        self.step_picker = ctk.CTkOptionMenu(add_row, values=target_names, width=220)
        self.step_picker.grid(row=0, column=0, padx=(0, 8))
        ctk.CTkButton(add_row, text="Add Step", width=90, command=self._add_step).grid(row=0, column=1)

        self.steps_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.steps_frame.grid(row=6, column=0, padx=16, pady=(10, 0), sticky="w")

        _section_header(body, "Looping", 7)
        self.loop_chk = ctk.CTkCheckBox(body, text="Repeat this run", command=self._on_loop_toggle)
        if existing and existing.loop:
            self.loop_chk.select()
        self.loop_chk.grid(row=9, column=0, padx=16, pady=(4, 0), sticky="w")

        self.loop_count_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.loop_count_frame.grid(row=10, column=0, padx=16, pady=(8, 0), sticky="w")
        ctk.CTkLabel(self.loop_count_frame, text="Repeat count (0 = loop forever)").grid(row=0, column=0, sticky="w")
        self.loop_count_entry = ctk.CTkEntry(self.loop_count_frame, width=100)
        self.loop_count_entry.insert(0, str(existing.loop_count if existing else 0))
        self.loop_count_entry.grid(row=1, column=0, sticky="w", pady=(2, 0))

        self._refresh_steps_display()
        self._on_loop_toggle()
        _bring_to_front(self)

    def _on_loop_toggle(self):
        if self.loop_chk.get():
            self.loop_count_frame.grid()
        else:
            self.loop_count_frame.grid_remove()

    def _add_step(self):
        name = self.step_picker.get()
        if name and name != "(no targets)":
            self.staged_steps.append(name)
            self._refresh_steps_display()

    def _remove_step(self, index: int):
        del self.staged_steps[index]
        self._refresh_steps_display()

    def _move_step(self, index: int, delta: int):
        new_index = index + delta
        if 0 <= new_index < len(self.staged_steps):
            self.staged_steps[index], self.staged_steps[new_index] = self.staged_steps[new_index], self.staged_steps[index]
            self._refresh_steps_display()

    def _refresh_steps_display(self):
        for child in self.steps_frame.winfo_children():
            child.destroy()
        if not self.staged_steps:
            ctk.CTkLabel(self.steps_frame, text="No steps yet — add one above.", text_color=TEXT_FAINT).grid(
                row=0, column=0, sticky="w"
            )
            return
        for i, name in enumerate(self.staged_steps):
            row = ctk.CTkFrame(self.steps_frame, fg_color=SURFACE, corner_radius=6)
            row.grid(row=i, column=0, sticky="w", pady=3)
            _badge(row, str(i + 1), ACCENT).grid(row=0, column=0, padx=(8, 8), pady=6)
            ctk.CTkLabel(row, text=name, width=190, anchor="w").grid(row=0, column=1, padx=(0, 8))
            ctk.CTkButton(row, text="▲", width=28, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                          command=lambda i=i: self._move_step(i, -1)).grid(row=0, column=2, padx=2)
            ctk.CTkButton(row, text="▼", width=28, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                          command=lambda i=i: self._move_step(i, 1)).grid(row=0, column=3, padx=2)
            ctk.CTkButton(row, text="✕", width=28, fg_color=DANGER, hover_color=DANGER_HOVER,
                          command=lambda i=i: self._remove_step(i)).grid(row=0, column=4, padx=(2, 8))

    def _save(self):
        name = self.name_entry.get().strip()
        if not name:
            self.error_label.configure(text="Name is required.")
            return
        if not self.staged_steps:
            self.error_label.configure(text="Add at least one step.")
            return
        try:
            loop_count = max(0, int(self.loop_count_entry.get() or 0))
        except ValueError:
            self.error_label.configure(text="Repeat count must be a number.")
            return

        try:
            run = Run(name=name, steps=list(self.staged_steps), loop=bool(self.loop_chk.get()), loop_count=loop_count)
        except ValueError as exc:
            self.error_label.configure(text=str(exc))
            return

        self.on_save(run, self.existing)
        self.destroy()


class ScrAutoClickerApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("ScrAutoClicker")
        self.geometry("980x680")
        self.minsize(820, 560)
        icon_file = os.path.join(paths.bundle_dir(), "assets", "icon.ico")
        if os.path.isfile(icon_file):
            try:
                if sys.platform == "win32":
                    self.iconbitmap(icon_file)
                else:
                    # iconbitmap only takes .ico on Windows; elsewhere use a photo.
                    self._icon_photo = ImageTk.PhotoImage(Image.open(icon_file).convert("RGBA"))
                    self.iconphoto(True, self._icon_photo)
            except Exception:
                pass

        self.config_path = paths.config_path()
        if not os.path.isfile(self.config_path):
            create_default_config(self.config_path)
        self.config: AppConfig = load_config(self.config_path)

        self.engine: Optional[Engine] = None
        self.engine_thread: Optional[threading.Thread] = None
        self.tray_icon = None  # pystray.Icon while minimized to the tray
        self.run_engines: dict = {}   # run name -> RunEngine
        self.run_threads: dict = {}   # run name -> threading.Thread

        self._log_queue: queue.Queue = queue.Queue()
        _setup_logging(self._log_queue)
        self.log = logging.getLogger("autoclicker.gui")
        for warning in platform_check.environment_warnings():
            self.log.warning(warning)

        self._build_ui()
        self._refresh_target_list()
        self._refresh_run_list()
        self.after(150, self._drain_log_queue)

        self._hotkey_listener = keyboard.Listener(on_press=self._on_key_press)
        try:
            self._hotkey_listener.start()
        except Exception:
            self.log.exception("global hotkeys unavailable; use the Start/Stop buttons or the tray")

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- UI construction ----------

    def _build_ui(self):
        self._status = "idle"

        top = ctk.CTkFrame(self, fg_color=SURFACE, corner_radius=10)
        top.pack(fill="x", padx=12, pady=(12, 6))

        self.start_btn = ctk.CTkButton(top, text="▶  Start", width=110, command=self._start_engine)
        self.start_btn.pack(side="left", padx=(10, 4), pady=10)
        self.stop_btn = ctk.CTkButton(top, text="⏹  Stop", width=100, fg_color=DANGER, hover_color=DANGER_HOVER,
                                       state="disabled", command=self._stop_engine)
        self.stop_btn.pack(side="left", padx=4, pady=10)

        self.dry_run_switch = ctk.CTkSwitch(top, text="Dry run (safe — logs only, never clicks)", command=self._on_dry_run_toggle)
        if self.config.settings.dry_run:
            self.dry_run_switch.select()
        self.dry_run_switch.pack(side="left", padx=20)

        status_pill = ctk.CTkFrame(top, fg_color=NEUTRAL, corner_radius=14)
        status_pill.pack(side="right", padx=(4, 10), pady=10)
        self.status_label = ctk.CTkLabel(
            status_pill, text="●  Idle", text_color=TEXT_MUTED, font=FONT_HEADING,
        )
        self.status_label.pack(padx=14, pady=4)

        ctk.CTkButton(top, text="⚙  Settings", width=100, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                      command=self._open_settings).pack(side="right", padx=4)

        self.hotkey_label = ctk.CTkLabel(self, text=self._hotkey_text(), font=FONT_SMALL, text_color=TEXT_FAINT)
        self.hotkey_label.pack(anchor="w", padx=20)

        self.tabview = ctk.CTkTabview(self)
        self.tabview.pack(fill="both", expand=True, padx=12, pady=(8, 6))
        targets_tab = self.tabview.add("Targets")
        runs_tab = self.tabview.add("Runs")

        add_bar = ctk.CTkFrame(targets_tab, fg_color="transparent")
        add_bar.pack(fill="x", pady=(4, 4))
        ctk.CTkButton(add_bar, text="+ Template Target", fg_color=NEUTRAL, hover_color=BADGE_COLORS["template"],
                      command=lambda: self._open_target_dialog("template")).pack(side="left", padx=4)
        ctk.CTkButton(add_bar, text="+ Text Target", fg_color=NEUTRAL, hover_color=BADGE_COLORS["text"],
                      command=lambda: self._open_target_dialog("text")).pack(side="left", padx=4)
        ctk.CTkButton(add_bar, text="+ Color Target", fg_color=NEUTRAL, hover_color=BADGE_COLORS["color"],
                      command=lambda: self._open_target_dialog("color")).pack(side="left", padx=4)
        ctk.CTkButton(add_bar, text="+ AI Target", fg_color=NEUTRAL, hover_color=BADGE_COLORS["ai"],
                      command=lambda: self._open_target_dialog("ai")).pack(side="left", padx=4)

        self.target_list = ctk.CTkScrollableFrame(targets_tab, label_text="")
        self.target_list.pack(fill="both", expand=True, pady=(4, 4))

        run_add_bar = ctk.CTkFrame(runs_tab, fg_color="transparent")
        run_add_bar.pack(fill="x", pady=(4, 4))
        ctk.CTkButton(run_add_bar, text="+ New Run", command=self._open_run_dialog).pack(side="left", padx=4)
        ctk.CTkLabel(
            run_add_bar, text="A run plays existing targets back in order, once or on a loop.",
            font=FONT_SMALL, text_color=TEXT_FAINT,
        ).pack(side="left", padx=12)

        self.run_list = ctk.CTkScrollableFrame(runs_tab, label_text="")
        self.run_list.pack(fill="both", expand=True, pady=(4, 4))

        log_frame = ctk.CTkFrame(self, fg_color=SURFACE, corner_radius=10)
        log_frame.pack(fill="both", expand=False, padx=12, pady=(0, 12))
        log_header = ctk.CTkFrame(log_frame, fg_color="transparent")
        log_header.pack(fill="x")
        ctk.CTkLabel(log_header, text="Log", font=FONT_HEADING, text_color=TEXT_MUTED).pack(side="left", padx=10, pady=6)
        ctk.CTkButton(log_header, text="Clear", width=60, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                      command=self._clear_log).pack(side="right", padx=8, pady=4)
        self.log_box = ctk.CTkTextbox(log_frame, height=160, font=FONT_MONO, fg_color="#1a1a1a")
        self.log_box.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.log_box.configure(state="disabled")
        for tag, color in LOG_TAG_COLORS.items():
            self.log_box.tag_config(tag, foreground=color)
        # Any log line mentioning "at (x, y)" (MATCH / performed / dry-run
        # lines all do) becomes clickable -- shows a marker at that screen
        # position so you can see exactly where it landed.
        self.log_box.tag_config("coord", underline=True)
        self.log_box.tag_bind("coord", "<Enter>", lambda e: self.log_box.configure(cursor="hand2"))
        self.log_box.tag_bind("coord", "<Leave>", lambda e: self.log_box.configure(cursor=""))
        self.log_box.tag_bind("coord", "<Button-1>", self._on_log_coord_click)

    def _hotkey_text(self) -> str:
        s = self.config.settings
        return (
            f"Hotkeys: {s.start_hotkey.upper()} = start · {s.toggle_hotkey.upper()} = pause/resume · "
            f"{s.panic_hotkey.upper()} = stop · move mouse to a screen corner = emergency stop"
        )

    # ---------- target list ----------

    def _refresh_target_list(self):
        for child in self.target_list.winfo_children():
            child.destroy()

        if not self.config.targets:
            _empty_state(
                self.target_list, "◎", "No targets yet",
                "Add a Template, Text, Color, or AI target above to get started.",
            )
            return

        for target in self.config.targets:
            accent = BADGE_COLORS[target.match] if target.enabled else NEUTRAL
            row, _ = _make_row(self.target_list, accent)
            name_color = TEXT_FAINT if not target.enabled else None
            summary_color = TEXT_FAINT if not target.enabled else TEXT_MUTED

            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=(10, 8), pady=8)
            header = ctk.CTkFrame(info, fg_color="transparent")
            header.pack(anchor="w")
            _badge(header, BADGE_LABELS[target.match], accent if target.enabled else NEUTRAL_HOVER).pack(side="left", padx=(0, 8))
            name_label = ctk.CTkLabel(header, text=target.name, font=FONT_NAME)
            if name_color:
                name_label.configure(text_color=name_color)
            name_label.pack(side="left")
            ctk.CTkLabel(info, text=self._target_summary(target), font=FONT_SMALL, text_color=summary_color).pack(
                anchor="w", pady=(3, 0)
            )

            btns = ctk.CTkFrame(row, fg_color="transparent")
            btns.pack(side="right", padx=8)
            toggle_text = "Enable" if not target.enabled else "Disable"
            toggle_color = ACCENT if not target.enabled else NEUTRAL
            toggle_hover = ACCENT_BRIGHT if not target.enabled else NEUTRAL_HOVER
            ctk.CTkButton(btns, text=toggle_text, width=72, fg_color=toggle_color, hover_color=toggle_hover,
                          command=lambda t=target: self._toggle_target_enabled(t)).pack(side="left", padx=4)
            ctk.CTkButton(btns, text="Edit", width=64, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                          command=lambda t=target: self._open_target_dialog(t.match, t)).pack(side="left", padx=4)
            ctk.CTkButton(btns, text="Delete", width=64, fg_color=DANGER, hover_color=DANGER_HOVER,
                          command=lambda t=target: self._delete_target(t)).pack(side="left", padx=4)

    def _toggle_target_enabled(self, target: Target):
        target.enabled = not target.enabled
        self.save_and_refresh()
        self.log.info("target '%s' %s", target.name, "enabled" if target.enabled else "disabled")

    @staticmethod
    def _target_summary(target: Target) -> str:
        if target.match == "template":
            what = "Image match" + (" (any size)" if target.scales else "")
        elif target.match == "text":
            what = f'Text: "{target.text}"'
        elif target.match == "color":
            what = f"Color {target.color}"
        else:
            instr = (target.instruction or "")[:50]
            what = f'AI: "{instr}{"…" if len(target.instruction or "") > 50 else ""}"'
        if target.region:
            what += " in area"
        if target.all_matches:
            what += ", every match"
        action = f"press {'+'.join(target.keys or [])}" if target.action == "key" else target.action
        if target.action == "key" and target.hold:
            action += f" ({target.hold:g}s)"
        once = " (once)" if target.once else ""
        disabled = " — disabled" if not target.enabled else ""
        return f"{what} → {action}{once}{disabled}"

    def _open_target_dialog(self, match_type: str, existing: Optional[Target] = None):
        TargetDialog(self, match_type, self._on_target_saved, existing)

    def _on_target_saved(self, target: Target, existing: Optional[Target]):
        if existing is not None and existing in self.config.targets:
            idx = self.config.targets.index(existing)
            self.config.targets[idx] = target
        else:
            self.config.targets.append(target)
        self.save_and_refresh()
        self.log.info("target '%s' saved", target.name)

    def _delete_target(self, target: Target):
        if not messagebox.askyesno("Delete target", f"Delete target '{target.name}'?"):
            return
        self.config.targets.remove(target)
        self.save_and_refresh()
        self.log.info("target '%s' deleted", target.name)

    def save_and_refresh(self):
        try:
            save_config(self.config, self.config_path)
        except Exception:
            self.log.exception("failed to save config.yaml")
        self._refresh_target_list()
        self._refresh_run_list()
        self.hotkey_label.configure(text=self._hotkey_text())

    # ---------- runs ----------

    def _refresh_run_list(self):
        for child in self.run_list.winfo_children():
            child.destroy()

        if not self.config.runs:
            _empty_state(
                self.run_list, "▶", "No runs yet",
                "Build one from your existing targets to play them back in order.",
            )
            return

        for run in self.config.runs:
            active = run.name in self.run_engines
            row, _ = _make_row(self.run_list, ACCENT if active else NEUTRAL)

            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=(10, 8), pady=8)
            header = ctk.CTkFrame(info, fg_color="transparent")
            header.pack(anchor="w")
            if active:
                _badge(header, "●", ACCENT).pack(side="left", padx=(0, 8))
            ctk.CTkLabel(header, text=run.name, font=FONT_NAME).pack(side="left")
            ctk.CTkLabel(info, text=self._run_summary(run), font=FONT_SMALL, text_color=TEXT_MUTED).pack(
                anchor="w", pady=(3, 0)
            )

            btns = ctk.CTkFrame(row, fg_color="transparent")
            btns.pack(side="right", padx=8)
            if active:
                ctk.CTkButton(btns, text="Pause/Resume", width=110, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                              command=lambda r=run: self._toggle_run_pause(r)).pack(side="left", padx=4)
                ctk.CTkButton(btns, text="Stop", width=64, fg_color=DANGER, hover_color=DANGER_HOVER,
                              command=lambda r=run: self._stop_run(r)).pack(side="left", padx=4)
            else:
                ctk.CTkButton(btns, text="Start", width=64, command=lambda r=run: self._start_run(r)).pack(
                    side="left", padx=4
                )
                ctk.CTkButton(btns, text="Edit", width=64, fg_color=NEUTRAL, hover_color=NEUTRAL_HOVER,
                              command=lambda r=run: self._open_run_dialog(r)).pack(side="left", padx=4)
                ctk.CTkButton(btns, text="Delete", width=64, fg_color=DANGER, hover_color=DANGER_HOVER,
                              command=lambda r=run: self._delete_run(r)).pack(side="left", padx=4)

    @staticmethod
    def _run_summary(run: Run) -> str:
        if not run.loop:
            loop_text = "runs once"
        elif run.loop_count:
            loop_text = f"repeats {run.loop_count}x"
        else:
            loop_text = "loops forever"
        return f"{len(run.steps)} step(s): {' → '.join(run.steps)} — {loop_text}"

    def _open_run_dialog(self, existing: Optional[Run] = None):
        if not self.config.targets:
            messagebox.showinfo("No targets yet", "Add at least one target before building a run.")
            return
        RunDialog(self, self._on_run_saved, existing)

    def _on_run_saved(self, run: Run, existing: Optional[Run]):
        if existing is not None and existing in self.config.runs:
            idx = self.config.runs.index(existing)
            self.config.runs[idx] = run
        else:
            self.config.runs.append(run)
        self.save_and_refresh()
        self.log.info("run '%s' saved", run.name)

    def _delete_run(self, run: Run):
        if run.name in self.run_engines:
            messagebox.showinfo("Run active", "Stop this run before deleting it.")
            return
        if not messagebox.askyesno("Delete run", f"Delete run '{run.name}'?"):
            return
        self.config.runs.remove(run)
        self.save_and_refresh()
        self.log.info("run '%s' deleted", run.name)

    def _start_run(self, run: Run):
        if run.name in self.run_engines:
            return
        run_engine = RunEngine(self.config, run)
        thread = threading.Thread(target=run_engine.run_loop, daemon=True)
        self.run_engines[run.name] = run_engine
        self.run_threads[run.name] = thread
        thread.start()
        self._refresh_run_list()

    def _toggle_run_pause(self, run: Run):
        run_engine = self.run_engines.get(run.name)
        if run_engine:
            run_engine.toggle()

    def _stop_run(self, run: Run):
        run_engine = self.run_engines.pop(run.name, None)
        self.run_threads.pop(run.name, None)
        if run_engine:
            run_engine.stop()
        self._refresh_run_list()

    def _check_run_liveness(self):
        """Runs without looping (or with a finite loop_count) finish on their
        own -- notice when that happens so the row switches back to
        Start/Edit/Delete without the user having to click Stop first."""
        changed = False
        for name in list(self.run_threads.keys()):
            thread = self.run_threads.get(name)
            if thread is not None and not thread.is_alive():
                self.run_threads.pop(name, None)
                self.run_engines.pop(name, None)
                changed = True
        if changed:
            self._refresh_run_list()

    def _check_engine_liveness(self):
        """The engine can now end on its own (the corner failsafe stops it),
        so when its thread dies, reset the controls and bring the window back
        from the tray instead of showing "Running" forever."""
        if self.engine and self.engine_thread and not self.engine_thread.is_alive():
            self._stop_engine()

    # ---------- settings ----------

    def _open_settings(self):
        SettingsDialog(self, self)

    # ---------- engine control ----------

    def _on_dry_run_toggle(self):
        self.config.settings.dry_run = bool(self.dry_run_switch.get())
        self.save_and_refresh()

    def _set_status(self, status: str):
        colors = {"running": ACCENT, "paused": "#e8b339", "idle": TEXT_MUTED}
        labels = {"running": "●  Running", "paused": "●  Paused", "idle": "●  Idle"}
        self._status = status
        self.status_label.configure(text=labels[status], text_color=colors[status])
        if status == "running":
            self._pulse_status()

    def _pulse_status(self):
        """A slow, subtle two-tone alternation on the status dot while the
        engine is running -- a continuous state indicator, not a per-action
        animation, so it stays calm rather than distracting."""
        if self._status != "running":
            return
        current = self.status_label.cget("text_color")
        self.status_label.configure(text_color=ACCENT_BRIGHT if current == ACCENT else ACCENT)
        self.after(700, self._pulse_status)

    def _start_engine(self):
        if self.engine_thread and self.engine_thread.is_alive():
            return
        if not any(t.enabled for t in self.config.targets):
            messagebox.showinfo("No enabled targets", "Add or enable at least one target before starting.")
            return
        self.engine = Engine(self.config)
        self.engine_thread = threading.Thread(target=self.engine.run, daemon=True)
        self.engine_thread.start()
        self._set_status("running")
        self.start_btn.configure(text="⏸  Pause", command=self._toggle_pause)
        self.stop_btn.configure(state="normal")
        # Hide the window so the app's own UI (e.g. a target's name/buttons)
        # can never end up inside a screenshot it then scans and clicks on.
        self.iconify()
        self._show_tray_icon()

    def _toggle_pause(self):
        if not self.engine:
            return
        self.engine.toggle()
        if self.engine.running.is_set():
            self._set_status("running")
            self.start_btn.configure(text="⏸  Pause")
        else:
            self._set_status("paused")
            self.start_btn.configure(text="▶  Resume")

    def _stop_engine(self):
        if self.engine:
            self.engine.stop()
        self.engine = None
        self._set_status("idle")
        self.start_btn.configure(text="▶  Start", command=self._start_engine)
        self.stop_btn.configure(state="disabled")
        self._hide_tray_icon()
        self.deiconify()
        self.lift()
        self.focus_force()

    # ---------- system tray ----------

    def _show_tray_icon(self):
        if self.tray_icon is not None or not _tray_available():
            return
        menu = pystray.Menu(
            pystray.MenuItem("Show ScrAutoClicker", self._tray_show, default=True),
            pystray.MenuItem("Pause / Resume", self._tray_toggle_pause),
            pystray.MenuItem("Stop", self._tray_stop),
            pystray.MenuItem("Quit", self._tray_quit),
        )
        icon = pystray.Icon("scrautoclicker", _tray_image(), "ScrAutoClicker — running", menu)
        self.tray_icon = icon

        def _setup(started):
            # A custom setup function must make the icon visible itself.
            started.visible = True
            if started.HAS_NOTIFICATION:  # not available on Xorg
                try:
                    started.notify(
                        "Running in the background. Right-click the tray icon to reopen, pause, or stop.",
                        "ScrAutoClicker",
                    )
                except Exception:
                    pass

        def _run(ic):
            try:
                ic.run(setup=_setup)
            except Exception:
                self.log.exception("tray icon failed; the window stays minimized instead")

        threading.Thread(target=_run, args=(icon,), daemon=True).start()

    def _hide_tray_icon(self):
        if self.tray_icon is not None:
            self.tray_icon.stop()
            self.tray_icon = None

    def _tray_show(self, icon=None, item=None):
        self.after(0, self._restore_from_tray)

    def _restore_from_tray(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def _tray_toggle_pause(self, icon=None, item=None):
        self.after(0, self._toggle_pause)

    def _tray_stop(self, icon=None, item=None):
        self.after(0, self._stop_engine)

    def _tray_quit(self, icon=None, item=None):
        self.after(0, self._on_close)

    def _on_key_press(self, key):
        name = _pynput_key_name(key)
        settings = self.config.settings
        if name == settings.start_hotkey.lower():
            self.after(0, self._start_engine)
        elif self.engine:
            if name == settings.toggle_hotkey.lower():
                self.after(0, self._toggle_pause)
            elif name == settings.panic_hotkey.lower():
                self.after(0, self._stop_engine)

    # ---------- log console ----------

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _on_log_coord_click(self, event):
        index = self.log_box.index(f"@{event.x},{event.y}")
        line_text = self.log_box.get(f"{index} linestart", f"{index} lineend")
        match = _COORD_RE.search(line_text)
        if match:
            _show_coordinate_marker(self, int(match.group(1)), int(match.group(2)))

    def _drain_log_queue(self):
        drained = False
        try:
            while True:
                line = self._log_queue.get_nowait()
                self.log_box.configure(state="normal")
                tags = (_classify_log_line(line),)
                if _COORD_RE.search(line):
                    tags += ("coord",)
                self.log_box.insert("end", line + "\n", tags)
                drained = True
        except queue.Empty:
            pass
        if drained:
            total_lines = int(self.log_box.index("end-1c").split(".")[0])
            if total_lines > 2000:
                self.log_box.delete("1.0", f"{total_lines - 1500}.0")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self._check_run_liveness()
        self._check_engine_liveness()
        self.after(150, self._drain_log_queue)

    # ---------- lifecycle ----------

    def _on_close(self):
        if self.engine:
            self.engine.stop()
        for run_engine in self.run_engines.values():
            run_engine.stop()
        self._hide_tray_icon()
        self._hotkey_listener.stop()
        self.destroy()


def main():
    app = ScrAutoClickerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
