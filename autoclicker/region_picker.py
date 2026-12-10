"""Fullscreen overlay for drag-selecting a screen rectangle -- used both to
capture a template image and to set settings.region. Captures a screenshot
first and displays it as the overlay background, so the picker itself never
appears in the captured/selected area.

On HiDPI displays (macOS Retina) the screenshot has more pixels than the
screen has coordinates. The overlay shows it scaled down to screen size, the
returned box is in screen coordinates, and the cropped template keeps full
pixel resolution so it matches the frames capture.grab() returns."""
from __future__ import annotations

import tkinter as tk

import mss
from PIL import Image, ImageTk

from .ui_fonts import UI_FONT


def open_mss():
    factory = getattr(mss, "MSS", None) or mss.mss  # mss 10 renamed mss.mss to mss.MSS
    return factory()


def pick_region(root: tk.Misc):
    """Opens the overlay and returns (x, y, w, h, cropped_image) in absolute
    screen coordinates, or None if the user cancelled (Esc / too-small drag).
    `cropped_image` is a PIL.Image of just the selected area."""
    with open_mss() as sct:
        monitor = sct.monitors[1]  # primary monitor, matches capture.grab()'s default
        shot = sct.grab(monitor)
    full_image = Image.frombytes("RGB", shot.size, shot.rgb)
    scale = shot.width / monitor["width"] if monitor["width"] else 1.0
    display_image = full_image
    if scale != 1.0:
        display_image = full_image.resize((monitor["width"], monitor["height"]), Image.LANCZOS)

    result = {}

    overlay = tk.Toplevel(root)
    overlay.attributes("-fullscreen", True)
    overlay.attributes("-topmost", True)
    overlay.configure(cursor="crosshair")

    photo = ImageTk.PhotoImage(display_image)
    canvas = tk.Canvas(overlay, cursor="crosshair", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    canvas.create_image(0, 0, image=photo, anchor="nw")
    canvas.image = photo  # keep a reference -- tkinter drops it otherwise

    canvas.create_text(
        monitor["width"] // 2, 28,
        text="Drag to select an area  •  Esc to cancel",
        fill="#00ff88", font=(UI_FONT, 15, "bold"),
    )

    start = {}
    rect_id = [None]

    def on_press(event):
        start["x"], start["y"] = event.x, event.y
        if rect_id[0] is not None:
            canvas.delete(rect_id[0])
        rect_id[0] = canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline="#00ff88", width=2,
        )

    def on_drag(event):
        if rect_id[0] is not None:
            canvas.coords(rect_id[0], start["x"], start["y"], event.x, event.y)

    def on_release(event):
        x0, y0 = start.get("x", event.x), start.get("y", event.y)
        x1, y1 = event.x, event.y
        x, y = min(x0, x1), min(y0, y1)
        w, h = abs(x1 - x0), abs(y1 - y0)
        overlay.destroy()
        if w >= 3 and h >= 3:
            crop_box = tuple(int(round(v * scale)) for v in (x, y, x + w, y + h))
            result["box"] = (
                monitor["left"] + x, monitor["top"] + y, w, h,
                full_image.crop(crop_box),
            )
        root.quit()

    def on_escape(_event):
        overlay.destroy()
        root.quit()

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    overlay.bind("<Escape>", on_escape)
    overlay.focus_force()

    root.mainloop()  # nested loop -- broken by the root.quit() calls above
    return result.get("box")
