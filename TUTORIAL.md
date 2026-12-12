# ScrAutoClicker — Getting Started

A friendly, step-by-step guide for people who just want to run the app and
set up their first target — no programming needed.

## What is this?

ScrAutoClicker watches your screen and clicks things for you, based on rules
you set up. There are three ways to tell it what to look for:

- **Template** — a picture of a button/icon you crop from your screen. It
  looks for that exact picture again.
- **Text** — a word or phrase (e.g. "Continue", "Accept"). It reads the
  screen with OCR and looks for that text.
- **AI** — you describe what you want in plain English (e.g. "the green
  Accept button in the bottom right"), and Claude (Anthropic's AI) looks at
  a screenshot and finds it for you. This is the most flexible option and
  the only one that needs an internet connection and an API key.

## 1. Get the app running

The easy way: open the
[latest release](https://github.com/dogukanby/scrautoclicker/releases/latest),
download **`ScrAutoClicker.exe`** under *Assets*, and skip to step 2. (If
you were given the exe directly, skip to step 2 as well.)

To build it yourself from this source folder instead:

```powershell
cd path\to\scrautoclicker
python -m venv venv
venv\Scripts\activate
pip install -r requirements-build.txt
pyinstaller --noconfirm --onefile --windowed --name ScrAutoClicker --icon assets\icon.ico --add-data "assets;assets" scrautoclicker_gui.py
```

The finished exe appears at `dist\ScrAutoClicker.exe`. Copy that one file
anywhere you like — a folder on your Desktop, a USB stick, wherever. It
doesn't need Python installed on the machine that runs it.

## 2. First launch

Double-click `ScrAutoClicker.exe`.

**Windows may show a blue "Windows protected your PC" screen.** This happens
to any app that isn't digitally signed by a big company — it doesn't mean
anything is wrong. Click **More info**, then **Run anyway**.

The first time it runs, ScrAutoClicker creates a few things right next to
the exe:

```
ScrAutoClicker.exe
config.yaml       <- your rules live here (edited for you by the app)
templates\        <- reference images you capture get saved here
logs\             <- autoclicker.log — a running record of everything it did
```

You never need to edit `config.yaml` by hand — the app does it for you every
time you add, edit, or delete something.

## 3. The window, at a glance

- **Top bar** — Start/Pause, Stop, a **Dry run** switch, and a status dot
  (gray = idle, green = running, orange = paused).
- **+ Template Target / + Text Target / + AI Target** — buttons to add a new
  rule.
- **Middle list** — every rule you've created, with Edit/Delete buttons.
- **Bottom panel** — a live log of what the app is doing.
- **Settings** (top-right) — timing, hotkeys, the scan area, and your Claude
  API key.

## 4. Dry run — read this before anything else

**Dry run is ON by default**, shown as the switch at the top. While it's on,
ScrAutoClicker will tell you in the log exactly what it *would* click, but
it will never actually move your mouse or click anything. Always set up and
test a new rule in dry run first. Only turn it off once you've confirmed in
the log that it's matching the right thing.

## 5. Adding a Template Target (match a picture)

Good for: buttons/icons that always look the same (same app, same zoom
level, same screen resolution).

1. Click **+ Template Target**.
2. Give it a name, e.g. `ok_button`.
3. Click **Capture Region…**. Your screen freezes and you'll see a
   crosshair — drag a small, tight box around just the button (no extra
   background — tighter crops match more reliably). Press **Esc** to cancel.
4. A little preview of your capture appears in the dialog.
5. Choose an **Action** — usually `click`.
6. Click **Save**.

**For games:** a captured box includes whatever was behind the object, so
a coin captured on grass won't match on sand. Instead, cut the object out
as a **PNG with a transparent background** (erase the background in any
image editor) and pick it with **Browse Image…**: only the visible part is
compared. If the game's camera zooms in and out, tick **Also find it
bigger or smaller** (it's slower, so pair it with an area, see below).

## 6. Adding a Text Target (match words)

Good for: buttons whose *position* moves around but whose *label* stays the
same, like "Sign Up" or "Continue".

1. Click **+ Text Target**.
2. Name it, then type the exact text to look for.
3. Turn on **Case sensitive** only if you need exact capital/lowercase
   matching (rare).
4. Turn on **Tolerate small OCR misreads** if the text is sometimes read
   with a wrong letter ("Dosva" instead of "Dosya"). Very short words always
   need an exact match, so "Save" won't click "Same".
5. Choose an action (click / double-click / right-click).
6. Save.

**Tips for reliable text matching:** use **Where to look → Pick Area…** to
read only the window or bar you care about: a small area is read at double
size, which is much more accurate, and faster. Turkish letters (ü, ş, ğ…)
are ignored when comparing, but for the best reading install Tesseract's
Turkish data and set **OCR language** to `tur+eng` in Settings (see
Troubleshooting).

> Text targets need **Tesseract OCR** installed separately — see
> Troubleshooting below if you get an OCR-related error in the log.

## 7. Adding an AI Target (describe it in plain English)

Good for: anything hard to pin down with a picture or exact text — "the
confirm button, it's blue and near the bottom", "the search box", "whatever
says the download is finished".

1. First, get an Anthropic API key (one-time setup):
   - Go to **console.anthropic.com**, sign in, and open **API Keys**.
   - Create a new key and copy it (it looks like `sk-ant-...`).
   - This is a paid service — new accounts typically get a small free credit,
     after that it's pay-as-you-go, priced per check. It's controllable (see
     the cost note below) but it is **not free** the way template/text
     matching is.
2. In ScrAutoClicker, open **Settings**, paste the key into
   **Anthropic API key**, and click **Save**.
3. Click **+ AI Target**, name it, and describe what to find, e.g.:
   > the red "Skip" button in the top-right corner
4. Pick an action and save.

**About cost:** every AI target check sends one screenshot to Claude, which
costs a small amount of money and takes a second or two to respond — much
slower and pricier than template/text matching. That's why AI targets are
checked on their own, slower timer (**AI check interval**, default 4
seconds, in Settings) instead of the fast 500ms loop used for the other two
match types. If you have several AI targets, or want it more responsive,
you can lower that interval — just know it directly increases how many API
calls (and how much money) you spend per minute. Watch the log the first
few times to get a feel for it.

## 7b. Adding a Color Target (match a color)

Good for: health and mana bars, markers on a minimap, an item that glows
when it's ready.

1. Click **+ Color Target** and name it.
2. Click **Pick From Screen…** and drag a box over the color you want; the
   dialog fills in its value (or type one, like `#d01e1e`).
3. **Tolerance** is how close a color has to be (higher = looser), and
   **Smallest patch** ignores specks smaller than that many pixels.
4. Under **Where to look**, click **Pick Area…** and drag a box around the
   spot to watch, e.g. just the health bar. Without an area, the biggest
   patch of that color anywhere on screen counts.
5. Choose an action and save.

## 7c. Options every target has

- **Where to look → Pick Area…** — search only that part of the screen for
  this target. Faster, and it can't match the same thing somewhere else.
- **Act on every match** — click every coin on screen in one go instead of
  only the best-looking one.
- **Action: key** — press a key instead of clicking, e.g. `1` for a potion,
  `space`, `f5` or `ctrl+s`. **Hold for** keeps it pressed that many seconds
  (e.g. `w` for 2 seconds to walk). Keys go to whichever window is active,
  so keep the game focused.

Example: a Color Target on the health bar with action `key` → `1` presses
your potion key whenever the bar turns red.

## 8. Running it

1. With **Dry run** on, click **Start**.
2. Do whatever on-screen action should trigger your rule, and watch the
   **log** panel at the bottom. You should see lines like:
   ```
   MATCH 'ok_button' score=0.94 at (812, 640)
   [DRY RUN] would click target 'ok_button' at (812, 640)
   ```
3. Happy with what you see? Flip **Dry run** off and click **Start** again
   (or just toggle it live — it takes effect immediately) to let it click
   for real.

**While it's running:**
- The hotkeys shown under the top bar (default **F6** = pause/resume,
  **F7** = stop) work even if the app window isn't focused.
- **Emergency stop:** slam your mouse into any corner of the screen. This is
  a built-in safety net (from the pyautogui library) that instantly aborts
  everything, no matter what.

## 9. Settings, explained

| Setting | What it means |
|---|---|
| Scan interval (ms) | How often the screen is checked for template/text targets. Lower = more responsive, higher = less CPU. |
| Template match strictness | How exact a picture match needs to be (0–1). Lower it slightly (e.g. 0.8) if a real match isn't being found; raise it if it's clicking the wrong thing. |
| Click cooldown (ms) | Minimum time between two clicks on the *same* target, so it doesn't double-click itself into a loop. |
| Mouse glide duration | How long the cursor takes to move to the target — mostly cosmetic. |
| Pause/resume & Stop hotkeys | Change if F6/F7 conflict with something else you use. |
| Scan region | By default the whole screen is scanned. If your target only ever appears in one corner or window, click **Set Region…** to restrict scanning to that area — it's noticeably faster. |
| Anthropic API key / AI model / AI check interval | Only needed if you use AI targets — see step 7. |
| OCR language(s) | Which language Tesseract reads text targets in. `eng` by default; `tur+eng` for Turkish screens once the Turkish data is installed. |

## 10. Reading the log

- `MATCH '<name>' score=... at (x, y)` — a target was found.
- `[DRY RUN] would <action> target '<name>'...` — dry run is on; nothing was
  actually clicked.
- `performed <action> on target '<name>'...` — a real click/type happened.
- `matcher failed for target '<name>'` — something went wrong checking that
  target (see Troubleshooting).
- `PAUSED` / `RESUMED` / `STOPPING` — hotkey or button activity.

Everything shown here is also saved to `logs\autoclicker.log`.

## Troubleshooting

**"Windows protected your PC" on launch.** Expected for an unsigned app —
click *More info* → *Run anyway*. See step 2.

**A text target never matches, or errors mention Tesseract.** Text
targets need Tesseract OCR installed separately (it's a free, separate
program, not part of ScrAutoClicker):
- Download from the UB-Mannheim build:
  `https://github.com/UB-Mannheim/tesseract/wiki`
- Install it with the default options. ScrAutoClicker finds it in its
  default folder (`C:\Program Files\Tesseract-OCR`) by itself. If you
  picked a different folder, either reinstall to the default one or set a
  `TESSERACT_CMD` environment variable to the full path of `tesseract.exe`.
- Template and AI targets don't need this at all.

**A template target stopped matching after it used to work.** The most
common cause is the target app changed size, moved monitors, or Windows
display scaling changed. Recapture the reference image (Edit the target →
Capture Region… again).

**An AI target errors with something about an API key or authentication.**
Open Settings and make sure a valid key is pasted into **Anthropic API
key**, then Save. Also double-check the key hasn't been revoked in the
Anthropic console.

**AI targets feel slow or expensive.** That's expected — see the cost note
in step 7. Use template or text targets wherever they'll work; save AI
targets for things that genuinely need judgment.

**The game shows a black screen to the app, or ignores clicks/keys.**
Switch the game to **borderless windowed** mode; in exclusive fullscreen
many games hand screen capture a black image. Some DirectX games also ignore
the kind of mouse and keyboard events the app sends.

**Text with Turkish letters is missed or misread.** Install Tesseract's
Turkish data: run the Tesseract installer again, tick **Turkish** under
*Additional language data*, then set **OCR language** to `tur+eng` in
Settings. Until then, **Tolerate small OCR misreads** and a small **Pick
Area…** help.

**Nothing happens even in dry run.** Check the log for `matcher failed`
lines, and make sure the app you're targeting is actually visible on
screen (not covered by another window) when it scans.

## A note on safety and terms of service

This tool clicks things a human told it to click, based on rules a human
wrote — nothing here is "smarter" than that, even the AI target just finds
things for you, it doesn't decide what to do on its own. Before pointing it
at any app, service, or game, check that automating it doesn't violate that
service's terms of use — this matters especially for games and paid
services, many of which explicitly prohibit automation. That check is on
you, per target; the tool can't do it for you.
