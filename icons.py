"""Generate crisp 32x32 anti-aliased tray icons (.ico) using Pillow if available."""

from __future__ import annotations

from pathlib import Path

from config_store import ASSETS_DIR

ICON_FILES = {
    "paused": ASSETS_DIR / "paused.ico",
    "running": ASSETS_DIR / "running.ico",
    "unknown": ASSETS_DIR / "unknown.ico",
}


def _draw_icon(state: str, out_path: Path) -> None:
    from PIL import Image, ImageDraw  # type: ignore

    # Draw at 4x resolution then downsample with LANCZOS for crisp anti-aliasing.
    size = 128
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    colors = {
        "paused": (16, 185, 129, 255),   # Emerald #10B981
        "running": (249, 115, 22, 255),  # Orange #F97316
        "unknown": (100, 116, 139, 255), # Slate #64748B
    }
    bg = colors.get(state, colors["unknown"])
    white = (255, 255, 255, 255)

    draw.ellipse((6, 6, size - 6, size - 6), fill=bg)

    if state == "paused":
        # Two crisp pause bars
        draw.rounded_rectangle((40, 34, 56, 94), radius=6, fill=white)
        draw.rounded_rectangle((72, 34, 88, 94), radius=6, fill=white)
    elif state == "running":
        # Lightning bolt representing active acceleration
        bolt = [
            (72, 24),
            (38, 68),
            (62, 68),
            (54, 104),
            (92, 56),
            (68, 56),
        ]
        draw.polygon(bolt, fill=white)
    else:
        # Clean question / neutral dot
        draw.ellipse((46, 46, 82, 82), fill=white)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="ICO", sizes=[(32, 32), (16, 16)])


def ensure_icons() -> dict[str, Path]:
    """Ensure all tray .ico files exist. Returns available state -> Path mapping."""
    result: dict[str, Path] = {}
    for state, path in ICON_FILES.items():
        try:
            if not path.exists():
                _draw_icon(state, path)
            if path.exists():
                result[state] = path
        except Exception:
            # Graceful fallback handled by Win32 stock icons in win_tray.py
            continue
    return result
