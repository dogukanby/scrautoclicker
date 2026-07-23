# ScrAutoClicker — AI Screen-Reading Autoclicker for Windows

![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6.svg)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)

ScrAutoClicker is a free, open-source autoclicker for Windows that scans
your screen on a loop, looks for things you've told it to look for, and
clicks or types when it finds them — a desktop GUI on top of an automation
engine that supports three ways to describe what to look for:

- `match: template` — a reference icon/button image, matched locally with
  OpenCV. Free, offline, fast.
- `match: text` — a word or phrase, read off the screen locally via
  Tesseract OCR. Free, offline, fast.
- `match: ai` — a plain-English description (e.g. "the blue Accept button"),
  found by sending a screenshot to Claude (Anthropic's API) each check. This
  is the only match type that needs the internet and an API key, and it
  costs a small amount per check — see `TUTORIAL.md` for setup and cost
  notes. Template/text matching never leaves your machine.

## Quick start (GUI)

**New to this app? Read [`TUTORIAL.md`](TUTORIAL.md) instead** — it's a
full walkthrough in plain language: getting the exe running, capturing your
first template, describing your first AI target, and troubleshooting.

To build the desktop app yourself:

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements-build.txt
pyinstaller --noconfirm --onefile --windowed --name ScrAutoClicker --icon assets\icon.ico --add-data "assets;assets" scrautoclicker_gui.py
```

This produces a single `dist\ScrAutoClicker.exe` — copy it anywhere and
double-click to run; no Python install needed on the target machine. The
GUI lets you add/edit/delete targets (including drag-selecting template
regions on screen), tune settings, and start/pause/stop, all without
touching `config.yaml` or a terminal.

The rest of this README documents the underlying engine and `config.yaml`
format — useful if you're editing the code, running it from the CLI, or
want to understand exactly what a target/action does.

## How it works

1. `config.yaml` defines a list of **targets**. Each target has a `match`
   type — `template`, `text`, or `ai` (see above) — plus, for template
   targets, a screenshot crop saved under `templates/`.
2. Each target has an **action**: `click`, `double_click`, `right_click`, or
   `type` (clicks the field then types text).
3. The engine (`autoclicker/engine.py`) grabs a screenshot every
   `poll_interval_ms`, checks every target against it, and fires the
   configured action when a match clears `confidence_threshold`. `ai`
   targets are throttled separately via `ai_poll_interval_ms`, since each
   check is a network call.
4. A per-target `click_cooldown_ms` stops it from re-clicking the same thing
   over and over every cycle, and `once: true` makes a target fire at most
   once per run.

## CLI setup (advanced / development)

### 1. Install Tesseract OCR (only needed if you use `match: text` targets)

Template-only configs don't need this at all.

- Download the Windows installer from the UB-Mannheim build:
  https://github.com/UB-Mannheim/tesseract/wiki
- Install it (default path is usually `C:\Program Files\Tesseract-OCR\tesseract.exe`).
- If it's not on your PATH, add this near the top of `main.py`:
  ```python
  import pytesseract
  pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
  ```

### 2. Install Python dependencies

```powershell
cd C:\Users\Doguk\Desktop\scrautoclicker
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

`requirements.txt` covers the GUI and CLI both (OpenCV, Tesseract binding,
`customtkinter`, `anthropic`, etc). Use `requirements-build.txt` instead if
you also want PyInstaller to build the exe.

### 3. Capture template images

For any `match: template` target, save a small, tightly-cropped screenshot of
just the button/icon (no surrounding UI chrome — the tighter the crop, the
more reliable the match) into `templates/`, e.g. `templates/example_ok_button.png`.
The Windows Snipping Tool (`Win+Shift+S`) works fine for this.

### 4. Edit `config.yaml`

Replace the example targets with your own. Keep `dry_run: true` while you're
setting things up — it logs what *would* be clicked without actually moving
the mouse, so you can verify matches are firing on the right things first.

### 5. Run it

```powershell
python main.py --config config.yaml
```

Flags:
- `--dry-run` — force dry-run regardless of what's in config.yaml.
- `--live` — force real clicking regardless of what's in config.yaml.

Hotkeys while running (configurable via `settings.toggle_hotkey` /
`settings.panic_hotkey`):
- **F6** — pause / resume the scan loop.
- **F7** — stop and exit.
- **Move the mouse to a screen corner (0,0)** at any time — this trips
  pyautogui's built-in failsafe and aborts immediately, even if hotkeys
  aren't being picked up by the focused window.

Logs are written to both the console and `logs/autoclicker.log`.

## Tuning matches

- Template matches too unreliable? Crop a tighter/smaller reference image,
  or lower `confidence_threshold` slightly (e.g. 0.8 instead of 0.85) — but
  going too low risks false-positive clicks on the wrong thing.
- Full-screen scanning is the slowest part of the loop. If you only ever
  need to look in one part of the screen, set `settings.region: [x, y, w, h]`
  to restrict both capture and OCR to that area — this meaningfully speeds
  up the poll loop.
- Template matching only finds *exact* pixel matches (same resolution/DPI
  scaling/theme). If the target app changes size or the OS display scaling
  changes, you'll need to recapture the template image.
- AI targets are the slowest and only paid option — each check is a network
  call to Claude. Keep `ai_poll_interval_ms` reasonably high (the default is
  4 seconds) unless you specifically need faster reaction time, and prefer
  template/text matching wherever they'll actually work.

## A note on scope

This is a generic UI-automation tool, similar in spirit to RPA tools like
AutoHotkey or Selenium/PyAutoGUI scripts — it clicks things a human told it
to click, based on rules a human wrote. Whatever you point it at, check that
automating it doesn't violate that application/service's terms of use (this
matters especially for games and paid services, many of which explicitly
prohibit automation) — that's on you to check per-target, not something this
tool can verify for you.

## Project layout

```
scrautoclicker/
  TUTORIAL.md               # start here if you just want to use the app
  config.yaml                # your rules live here
  main.py                     # CLI entry point / hotkeys
  scrautoclicker_gui.py        # PyInstaller entry point for the GUI/exe
  assets/icon.ico               # app icon
  requirements.txt
  requirements-build.txt         # requirements.txt + pyinstaller
  templates/                      # your reference icon/button images
  logs/                             # autoclicker.log written here at runtime
  dist/ScrAutoClicker.exe           # built exe (after running pyinstaller)
  autoclicker/
    config.py              # loads/saves/validates config.yaml
    paths.py                # exe-relative path resolution (config/templates/logs)
    capture.py                # mss screen capture
    matcher.py                 # OpenCV template match + Tesseract OCR search
    ai_matcher.py                # Claude vision match ("match: ai" targets)
    region_picker.py               # drag-to-select screen region overlay (GUI)
    actions.py                       # pyautogui click/type execution
    engine.py                         # the scan -> match -> act loop
    gui.py                             # CustomTkinter desktop frontend
```
