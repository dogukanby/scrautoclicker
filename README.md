# ScrAutoClicker — AI Screen-Reading Autoclicker

![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Platform: Windows | macOS | Linux (X11)](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux%20(X11)-0078D6.svg)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)

ScrAutoClicker is a free, open-source autoclicker for Windows, macOS and
Linux (X11) with a desktop GUI. It scans your screen on a loop, looks for things you've told it to look
for, and clicks or types when it finds them — using a reference image, exact
text via OCR, or a plain-English description read by Claude's vision model.

**New here?** [`TUTORIAL.md`](TUTORIAL.md) is a full, screenshot-free
walkthrough for non-technical users: downloading the exe, capturing your
first target, wiring up Claude, and troubleshooting. This README is the
technical reference — architecture, `config.yaml` format, and CLI usage.

## Features

- **Four ways to find things on screen**
  - `template` — match a cropped reference image with OpenCV (free, offline, fast).
    Transparent PNGs match only their visible part, so game sprites still
    match over a changing background, and templates can be searched at
    several sizes when a game or app zooms
  - `text` — match a word or phrase via Tesseract OCR (free, offline, fast)
  - `color` — find patches of a color, like a health bar or a marker (free, offline, fastest)
  - `ai` — describe what to find in plain English; Claude looks at a
    screenshot and locates it (needs an API key, costs a little per check)
- **Click, type or press keys** — including key combinations and holding a
  key down, e.g. press a potion key when the health bar turns red
- **Every match or just the best** — act on all coins/resources on screen in
  one pass, and give each target its own search area
- **Runs** — chain existing targets into an ordered sequence ("press A, then
  wait for B, then C"), optionally looping forever or a fixed number of times
- **Dry run by default** — logs what it *would* click without ever moving
  the mouse, until you flip it live
- **Per-target enable/disable** — turn a target off without deleting it
- **Configurable hotkeys** — start, pause/resume, and stop, set by
  pressing the key you want rather than typing its name
- **Minimizes to the system tray on start** — so the app's own window can
  never end up inside a screenshot it then scans and clicks on
- **Emergency stop** — slam the mouse into any screen corner to abort
  instantly, independent of everything else (built into pyautogui)
- **Packaged as a single `.exe`** — no Python required to run it

## Quick start (GUI)

On Windows, download **`ScrAutoClicker.exe`** from the
[latest release](https://github.com/dogukanby/scrautoclicker/releases/latest)
(under *Assets*) and double-click it. `dist/ScrAutoClicker.exe` in this repo
is updated with every release too.

To build the desktop app yourself:

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements-build.txt
pyinstaller --noconfirm --onefile --windowed --name ScrAutoClicker --icon assets\icon.ico --add-data "assets;assets" scrautoclicker_gui.py
```

This produces a single `dist\ScrAutoClicker.exe` — copy it anywhere and
double-click to run. (Releases are built the same way by GitHub Actions:
pushing a tag such as `v0.4.0` builds the exe on Windows, attaches it to the
release and commits it to `dist/`.) The GUI lets you add/edit/delete targets (including
drag-selecting template regions on screen), build runs, tune settings, and
start/pause/stop, all without touching `config.yaml` or a terminal.

On macOS and Linux, run the GUI from source instead (see
[Platform support](#platform-support) for the one-time setup):

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python scrautoclicker_gui.py
```

The rest of this README documents the underlying engine and `config.yaml`
format — useful if you're editing the code, running it from the CLI, or want
to understand exactly what a target/run/action does.

## How it works

ScrAutoClicker's `config.yaml` has two top-level concepts:

- **Targets** — independent, always-watching rules. Each has a `match` type
  (`template`, `text`, or `ai`) and an **action** (`click`, `double_click`,
  `right_click`, or `type`). The engine (`autoclicker/engine.py`) grabs a
  screenshot every `poll_interval_ms`, checks every *enabled* target against
  it, and fires the configured action the moment a match clears
  `confidence_threshold`. `ai` targets are throttled on their own, slower
  timer (`ai_poll_interval_ms`) since each check is a network call, and are
  gated by `ai_confidence_threshold` so low-confidence guesses are ignored.
  A per-target `click_cooldown_ms` stops it re-clicking the same thing every
  cycle, and `once: true` makes a target fire at most once per run.
- **Runs** (`autoclicker/run_engine.py`) — an ordered sequence built from
  existing targets, played back one step at a time: wait for step 1's target
  to appear, act, move to step 2, and so on. Optionally loop the whole
  sequence forever or a set number of times. Runs are independent of the
  target watcher and have their own Start/Pause/Stop per run in the GUI; from
  the command line, `run NAME` plays one ([below](#5-run-it)).

## Platform support

| | Windows | macOS | Linux |
|---|---|---|---|
| How to run | `ScrAutoClicker.exe` or from source | from source | from source |
| Desktop session | any | any | **X11 only** (not Wayland) |
| Tray icon while running | yes | no, minimizes to the Dock | if the desktop shows tray icons |
| Extra setup | none | grant permissions (below) | system packages (below) |

**macOS.** Give the app that runs ScrAutoClicker (Terminal, iTerm, your IDE,
or Python itself) these permissions under System Settings → Privacy &
Security, then restart it:
- **Screen Recording** — without it screenshots show only the wallpaper and
  nothing ever matches.
- **Accessibility** — needed to move the mouse and click.
- **Input Monitoring** — needed for the F5/F6/F7 hotkeys. On Mac keyboards
  you may need to hold Fn for the F-keys.

Retina displays are handled: screenshots are taken at full pixel resolution
and click positions are converted back to screen points. Templates captured
on a Retina screen won't match on a non-Retina one (and vice versa), like
any change in display scaling. Some pynput versions have had crashes with
global hotkeys on recent macOS releases; if the GUI quits when you press a
key, use the Start/Stop buttons and the corner failsafe instead and report
your macOS and Python versions in an issue.

**Linux.** Screen capture (mss) and mouse control (pyautogui) need an X11
session. On Wayland, capture comes back black and clicks don't reach other
apps, so log out and pick an Xorg session (e.g. "Ubuntu on Xorg") at the
login screen. The app logs a warning at startup if it detects Wayland.
On Debian/Ubuntu:

```bash
sudo apt install python3-tk python3-venv tesseract-ocr
```

GNOME hides tray icons unless an AppIndicator extension is enabled; without
one, the window just minimizes while running.

The GUI picks a font family each OS ships (Segoe UI, Helvetica Neue,
DejaVu Sans).

## Command line (scripts and AI agents)

Run it straight from GitHub with [uv](https://docs.astral.sh/uv/), no clone
or virtualenv needed:

```bash
uvx --from git+https://github.com/dogukanby/scrautoclicker scrautoclicker locate --text "Save"
```

`uvx --from git+...` checks GitHub for a newer version on every run, which
adds a second or two. If you use it often, install it once instead and the
`scrautoclicker` command starts right away:

```bash
uv tool install git+https://github.com/dogukanby/scrautoclicker   # then: uv tool update-shell, open a new terminal
uv tool upgrade scrautoclicker                                    # later, to update
```

(`pipx install git+https://github.com/dogukanby/scrautoclicker` works too.) `--text` also needs Tesseract installed
([below](#1-install-tesseract-ocr-only-needed-if-you-use-match-text-targets)),
and on macOS/Linux see [Platform support](#platform-support).

| Command | What it does |
|---|---|
| `locate` | Find a target and print where it is. Never clicks. |
| `click` | Find a target and click it once (`--action double_click/right_click`, `--offset DX DY`, `--dry-run`). |
| `type` | Find a field, click it, type `--write TEXT` (`--enter` to press Enter after). |
| `screenshot PATH` | Save the screen, or `--region X Y W H` of it, e.g. to look at it or cut a template. |
| `key KEY...` | Press a key or combination: `key e`, `key ctrl s`, `key w --hold 2`, `--repeat N`. |
| `pixel X Y` | Print the color at a point, or wait for it: `--is "#ff0000"` / `--is-not ...` with `--timeout`. |
| `watch` | Keep scanning for every target in a `config.yaml` (the classic mode, below). |
| `run NAME` | Play one of the config's runs: its targets in order, optionally looping (`--list` shows them; below). |

Pick what to look for with exactly one of `--text "Save"` (OCR),
`--image ok.png` (template), `--color "#d01e1e"` (color patches, largest
first; `--tolerance`, `--min-area`) or `--describe "the blue Submit button"`
(Claude vision; needs `ANTHROPIC_API_KEY`, and each check is a paid API call).

For games and anything with many similar objects:

```bash
scrautoclicker locate --image coin.png --all --scales auto     # every coin, at 60%-160% size
scrautoclicker click --image coin.png --all --between 0.2      # click them all
scrautoclicker click --image ore.png --near 960 540            # the one closest to your character
scrautoclicker locate --color "#d01e1e" --region 20 20 220 30  # is the health bar still red?
scrautoclicker pixel 120 28 --is-not "#d01e1e" --timeout 60    # wait until it isn't
scrautoclicker key 1                                           # then press the potion key
```

```bash
scrautoclicker locate --text "Save"
scrautoclicker click --image ok.png --timeout 30          # wait up to 30 s for it
scrautoclicker type --text "Name" --offset 170 0 --write "Ada" --enter
scrautoclicker click --describe "the Accept button in the cookie banner" --dry-run
```

By default `locate`, `click` and `type` check the screen once; `--timeout`
keeps checking (every `--interval` seconds, default 0.5, or 4 for
`--describe`) until it shows up. `--region X Y W H` limits the search area.

Reading text (`--text`) works best on a small area: an area of up to about
0.4 megapixels (`--region`) is read at double size, which makes small UI
text much more reliable, and it's faster. Accents are ignored when comparing
(`Düzenle` finds `Duzenle`), `--fuzzy` also accepts small misreads ("Dosva"
for "Dosya"; never for words of 4 letters or fewer, and only if there's no
exact match), and `--lang tur+eng` reads with Tesseract's Turkish data if
it's installed (see below).

Each one-shot command prints exactly one JSON object on stdout (logs go to
stderr), for example:

```json
{"command": "click", "mode": "text", "found": true, "dry_run": false, "checks": 1, "x": 232, "y": 162, "score": 1.0, "matched": "Continue", "action": "click", "action_at": [232, 162], "performed": true, "elapsed_s": 0.21}
```

For `--text`, `matched` holds just the words that matched and `line` the
whole OCR line they were read on; the click lands on the matched words, so a
menu bar read as one line ("File Edit View") still gets "File" clicked, not
the middle of the line. OCR lines that look like a `--text` command line
are skipped, so the terminal you ran the command from doesn't match its own
search word.

When nothing is found you get `"found": false` with `"reason"`:
`not_found`, `failsafe`, `error` (plus an `"error"` message) or
`interrupted`. Exit codes:

| Code | Meaning |
|---|---|
| `0` | Found (and acted, for `click`/`type`), or `watch`/`run` finished |
| `2` | Bad arguments, or the config failed to load or validate |
| `3` | Not found before the timeout (`watch --exit-when-done`: once-targets still pending; `run`: a step didn't appear before `--step-timeout` or `--timeout`) |
| `4` | Aborted by the corner failsafe |
| `5` | Runtime error, e.g. Tesseract missing, unreadable image, API error |
| `130` | Interrupted with Ctrl+C |

`type` can only type plain ASCII (a pyautogui limitation); the JSON includes a
`"warning"` listing any characters it skipped.

Installed copies (uvx/pipx/pip) keep `config.yaml`, `templates/` and `logs/`
in a per-user folder: `%LOCALAPPDATA%\ScrAutoClicker` on Windows,
`~/Library/Application Support/ScrAutoClicker` on macOS,
`~/.local/share/scrautoclicker` on Linux, or wherever `SCRAUTOCLICKER_HOME`
points. A git checkout keeps using its own folder, as before. The GUI is
available as `scrautoclicker-gui` when installed with the `gui` extra, e.g.
`uvx --from "scrautoclicker[gui] @ git+https://github.com/dogukanby/scrautoclicker" scrautoclicker-gui`.

## CLI setup (advanced / development)

### 1. Install Tesseract OCR (only needed if you use `match: text` targets)

Template- and AI-only configs don't need this at all.

- **macOS:** `brew install tesseract`
- **Linux:** `sudo apt install tesseract-ocr` (or your distro's package)

For text in other languages, also install that language's data and set
`ocr_lang` (Settings → OCR language in the app, or `--lang` on the command
line), e.g. `tur+eng` for Turkish UIs: on Windows, run the installer again and
tick the language under *Additional language data*; on macOS,
`brew install tesseract-lang`; on Linux, e.g. `sudo apt install tesseract-ocr-tur`.
Without it, Turkish letters are often misread (ü as "ii"), which accent
folding and `--fuzzy` only partly make up for.
- **Windows:** download the installer from the UB-Mannheim build:
  https://github.com/UB-Mannheim/tesseract/wiki
  and install it with the default options.

ScrAutoClicker finds Tesseract on its own: first `TESSERACT_CMD` if you set it,
then `tesseract` on your PATH, then the usual install folders
(`C:\Program Files\Tesseract-OCR`, `%LOCALAPPDATA%\Programs\Tesseract-OCR`,
`/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`). So the Windows installer
works without adding it to PATH. If you installed it somewhere else, set
`TESSERACT_CMD` to the full path of `tesseract.exe` (if that path doesn't
exist, a warning is logged and the other places are still checked).

### 2. Install Python dependencies

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

On macOS/Linux, activate with `source venv/bin/activate` instead.

`requirements.txt` covers the GUI and CLI both (OpenCV, Tesseract binding,
`customtkinter`, `anthropic`, `pystray`, etc). Use `requirements-build.txt`
instead if you also want PyInstaller to build the exe.

### 3. Capture template images

For any `match: template` target, save a small, tightly-cropped screenshot of
just the button/icon (no surrounding UI chrome — the tighter the crop, the
more reliable the match) into `templates/`, e.g. `templates/example_ok_button.png`.
The Windows Snipping Tool (`Win+Shift+S`) or macOS `Cmd+Shift+4` work fine
for this, or use the GUI's drag-to-select capture instead.

### 4. Edit `config.yaml`

Replace the example targets with your own. Keep `dry_run: true` while you're
setting things up — it logs what *would* be clicked without actually moving
the mouse, so you can verify matches are firing on the right things first.

### 5. Run it

```powershell
python main.py watch --config config.yaml
```

(`python main.py --config config.yaml`, without `watch`, still works.)
The one-shot commands above work from a checkout too, e.g.
`python main.py locate --text "Save"`.

Flags:
- `--dry-run` — force dry-run regardless of what's in config.yaml.
- `--live` — force real clicking regardless of what's in config.yaml.
- `--timeout SECONDS` — stop on its own after this many seconds. Without it
  the engine keeps scanning until you stop it.
- `--exit-when-done` — exit as soon as every enabled target has fired. Every
  enabled target must have `once: true`, otherwise it refuses to start.

Both exit flags are meant for scripts and AI agents driving the CLI, e.g.:

```powershell
python main.py watch --config task.yaml --dry-run --exit-when-done --timeout 30
```

To play one of the config's runs (an ordered "A, then B, then C" sequence of
its targets) instead of the watcher:

```powershell
python main.py run --config config.yaml --list     # the runs, their steps, and any step naming a missing target
python main.py run farm --config config.yaml --live --loops 10 --step-timeout 30 --timeout 600
```

- `--loops N` — play the sequence N times, instead of what the run's `loop` /
  `loop_count` say (`0` = until stopped).
- `--step-timeout SECONDS` — stop if one step's target doesn't show up within
  this long. Without it a step waits for as long as it takes, as in the GUI.
- `--timeout SECONDS`, `--dry-run`, `--live` — as for `watch`. The pause and
  stop hotkeys (F6 / F7 by default) and the screen-corner failsafe work too.

When it ends, `run` prints one JSON object on stdout (logs go to stderr), so
scripts and AI agents can chain it like the one-shot commands:

```json
{"command": "run", "run": "farm", "dry_run": false, "steps": ["open", "collect", "close"], "ok": true, "reason": "done", "loops_done": 10, "matches": 30, "performed": 30, "elapsed_s": 84.2}
```

`reason` is `done`, `stopped` (stop hotkey), `timeout`, `step_timeout`,
`failsafe`, `interrupted` or `error`. When the run didn't finish,
`stopped_at` names the step it was on (`{"step": 2, "target": "collect"}`,
counting from 1). `matches` counts step matches acted on, `performed` the
real clicks and key presses (0 in dry run).

`watch` exits `0` when every once-target fired (`--exit-when-done`), when
stopped with the panic hotkey, or when `--timeout` is reached without
`--exit-when-done`; `3` when `--timeout` hits while once-targets are still
pending; `4` on the corner failsafe; `2` for a bad config.

The last log line always says why it stopped and which once-targets are
still pending, e.g. `finished: reason=done, pending once-targets=none, exit code 0`.

Hotkeys while running (configurable via `settings.toggle_hotkey` /
`panic_hotkey`):
- **F6** — pause / resume.
- **F7** — stop and exit.
- **Move the mouse into any screen corner** at any time — this trips
  pyautogui's built-in failsafe and stops the engine, in dry-run and live
  mode alike, even if hotkeys aren't being picked up by the focused window.

The GUI additionally has a `start_hotkey` (default **F5**) that starts the
engine even while stopped, and lets you set all three hotkeys by pressing
the key you want instead of typing its name (Settings → Change…) — the CLI
doesn't need a start hotkey since running `main.py` already starts it.

Logs are written to both the console and `logs/autoclicker.log` next to
`main.py` (the folder is created on first run; installed copies use the
per-user folder above).

### `config.yaml` reference

**`settings`**

| Key | Default | Meaning |
|---|---|---|
| `poll_interval_ms` | `500` | How often the screen is checked for `template`/`text` targets |
| `confidence_threshold` | `0.85` | Template match strictness (0–1, higher = stricter) |
| `click_cooldown_ms` | `2000` | Minimum time between two clicks on the same target |
| `start_hotkey` | `f5` | Starts the scan loop, works even while stopped |
| `toggle_hotkey` | `f6` | Pauses/resumes the scan loop |
| `panic_hotkey` | `f7` | Stops the scan loop |
| `region` | `null` | `[x, y, w, h]` to restrict scanning to one area, or `null` for the whole primary monitor |
| `dry_run` | `true` | If true, logs matches but never actually clicks |
| `move_mouse_duration` | `0.1` | Seconds pyautogui takes to glide the mouse to a target |
| `anthropic_api_key` | `null` | Your Claude API key, or leave `null` to use the `ANTHROPIC_API_KEY` env var |
| `ai_model` | `claude-opus-4-8` | Which Claude model checks `match: ai` targets |
| `ai_poll_interval_ms` | `4000` | How often `ai` targets are allowed to call the API |
| `ai_confidence_threshold` | `0.6` | AI matches scoring below this confidence (0–1) are ignored |
| `ocr_lang` | `eng` | Tesseract language(s) for `text` targets, e.g. `tur+eng` (that language's data must be installed) |

**`targets[]`**

| Key | Applies to | Meaning |
|---|---|---|
| `name` | all | Unique identifier, also used as a step name in `runs` |
| `match` | all | `template`, `text`, `color`, or `ai` |
| `action` | all | `click`, `double_click`, `right_click`, `type`, or `key` |
| `template` | `match: template` | Path to the reference image under `templates/`. A PNG with transparency matches only its visible pixels |
| `scales` | `match: template` | Sizes to try, e.g. `[0.8, 1.0, 1.2]`, or `auto` (60%–160%). Default: as captured |
| `color` | `match: color` | `"#rrggbb"` to look for |
| `tolerance` | `match: color` | Allowed difference per RGB channel, 0–255 (default `30`) |
| `min_area` | `match: color` | Ignore patches smaller than this many pixels (default `20`) |
| `region` | all | `[x, y, w, h]`: search only this area for this target (overrides `settings.region`) |
| `all_matches` | not `ai` | Act on every match each scan, not just the best one (default `false`) |
| `keys` | `action: key` | Key or combination: `e`, `[ctrl, s]` or `ctrl+s`. Keys go to the focused window |
| `hold` | `action: key` | Seconds to hold the key(s) down (default `0`: a normal press) |
| `text` | `match: text` | The string to search for via OCR |
| `case_sensitive` | `match: text` | Exact-case matching (default `false`). Accents are always ignored |
| `fuzzy` | `match: text` | Accept small OCR misreads if there's no exact match (default `false`) |
| `instruction` | `match: ai` | Plain-English description of what to find |
| `button` | `click`/`double_click` | `left`, `right`, or `middle` |
| `click_offset` | any | `[x, y]` pixel offset applied after a match is found |
| `text` | `action: type` | Text to type (yes, same key as the OCR search string — disambiguated by `match`) |
| `press_enter_after` | `action: type` | Press Enter after typing (default `false`) |
| `once` | all | Fire at most once per run (default `false`) |
| `enabled` | all | Set to `false` to keep a target configured but skip it entirely (default `true`) |

**`runs[]`**

| Key | Meaning |
|---|---|
| `name` | Unique identifier |
| `steps` | Ordered list of target `name`s, played back one at a time |
| `loop` | Repeat the whole sequence after the last step (default `false`) |
| `loop_count` | Only used when `loop: true` — `0` loops forever, `N` repeats N times |

## Tuning matches

- Template matches too unreliable? Crop a tighter/smaller reference image,
  or lower `confidence_threshold` slightly (e.g. 0.8 instead of 0.85) — but
  going too low risks false-positive clicks on the wrong thing.
- Full-screen scanning is the slowest part of the loop. If you only ever
  need to look in one part of the screen, set `settings.region: [x, y, w, h]`
  to restrict both capture and OCR to that area — this meaningfully speeds
  up the poll loop, and for `ai` targets also lowers the image size (and
  therefore cost) sent to Claude each check.
- Template matching only finds *exact* pixel matches (same resolution/DPI
  scaling/theme). If the target app changes size or the OS display scaling
  changes, you'll need to recapture the template image.
- AI targets are the slowest and only paid option — each check is a network
  call to Claude. Keep `ai_poll_interval_ms` reasonably high (the default is
  4 seconds), write specific instructions with landmarks (e.g. "the button
  below X and above Y", not "a pressable button"), and prefer template/text
  matching wherever they'll actually work.

### Games

- Cut sprites out as **PNGs with a transparent background** (most image
  editors can erase the background). Only the visible pixels are compared,
  so a coin still matches whether it lies on grass, sand or water. A
  rectangular screenshot crop includes whatever was behind the object and
  stops matching when that changes.
- If the camera or UI zoom changes, use `scales: auto` (`--scales auto`):
  the template is tried from 60% to 160% of its size. That costs one match
  per size, so combine it with a `region` where you can.
- `all_matches: true` / `--all` acts on every match in one scan (collect all
  coins); `--near X Y` picks the match closest to a point, such as your
  character in the middle of the screen.
- `match: color` with a small `region` is the cheapest check there is:
  "is the health bar still red", "did the cooldown icon turn grey". Pair it
  with `action: key` to press a key when it happens.
- Use **borderless windowed** mode rather than exclusive fullscreen: in
  exclusive fullscreen many games hand screen capture a black image.
- Some DirectX games ignore the virtual key and mouse events pyautogui sends
  (they read hardware scan codes); in those, clicks and keys may do nothing.

## A note on scope

This is a generic UI-automation tool, similar in spirit to RPA tools like
AutoHotkey or Selenium/PyAutoGUI scripts — it clicks things a human told it
to click, based on rules a human wrote, even the `ai` match type just *finds*
things for you rather than deciding what to do on its own. Whatever you point
it at, check that automating it doesn't violate that application/service's
terms of use (this matters especially for games and paid services, many of
which explicitly prohibit automation) — that's on you to check per-target,
not something this tool can verify for you.

## Project layout

```
scrautoclicker/
  TUTORIAL.md               # start here if you just want to use the app
  config.yaml                # example rules + documentation
  main.py                     # runs the CLI from a checkout (same as `scrautoclicker`)
  pyproject.toml               # package metadata for uvx/pipx/pip
  scrautoclicker_gui.py        # PyInstaller entry point for the GUI/exe
  assets/icon.ico               # app icon
  requirements.txt
  requirements-build.txt         # requirements.txt + pyinstaller
  templates/                      # your reference icon/button images
  logs/                             # autoclicker.log written here at runtime
  dist/ScrAutoClicker.exe           # built exe (after running pyinstaller)
  autoclicker/
    config.py              # loads/saves/validates config.yaml (Settings/Target/Run)
    cli.py                 # `scrautoclicker` commands: watch, locate, click, type, screenshot
    finder.py               # one target -> matches (per-target area, every match), shared by the engines, GUI and CLI
    paths.py                # where config/templates/logs live (checkout, exe, or per-user folder)
    capture.py                # mss screen capture + frame-to-screen coordinate mapping (HiDPI)
    matcher.py                 # OpenCV template match (masks, scales) + color search + Tesseract OCR search
    ai_matcher.py                # Claude vision match ("match: ai" targets)
    region_picker.py               # drag-to-select screen region overlay (GUI)
    actions.py                       # pyautogui click/type execution
    engine.py                         # the scan -> match -> act loop for targets
    run_engine.py                      # the sequential step -> act -> loop executor for runs
    gui.py                              # CustomTkinter desktop frontend
    ui_fonts.py                          # per-OS font families
    platform_check.py                     # startup warnings (Wayland, macOS permissions)
```

## License

[MIT](LICENSE) — free to use, modify, and distribute, including
commercially, as long as the copyright notice stays attached.
