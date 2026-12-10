"""Font families per platform. Tk silently falls back to a default when a
family is missing, which looks noticeably off, so pick ones each OS ships."""
from __future__ import annotations

import sys

if sys.platform == "darwin":
    UI_FONT, MONO_FONT = "Helvetica Neue", "Menlo"
elif sys.platform.startswith("linux"):
    UI_FONT, MONO_FONT = "DejaVu Sans", "DejaVu Sans Mono"
else:
    UI_FONT, MONO_FONT = "Segoe UI", "Consolas"
