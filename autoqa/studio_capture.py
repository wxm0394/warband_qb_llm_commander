"""MIT-SHM zero-copy Xvfb screen capture and `mt_autotest_studio` 4-view contact sheet builder.

Implements Blueprint Sections 5.2 & 6.2:
- `MitShmCapturer`: wraps `python-mss` (X11 MIT-SHM 180 FPS fast path) with an injectable
  backend for deterministic offline testing.
- `compose_4view_contact_sheet`: stitches Front / Side / Back / CloseUp studio renders
  into a standard 2x2 labeled grid for high-precision VLM inspection (85%–91% clean-background split).
- `build_ffmpeg_vaapi_command`: constructs hardware-accelerated rolling `x11grab` recording command.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw

STUDIO_VIEWS: tuple[str, ...] = ("front", "side", "back", "closeup")


@dataclass(frozen=True)
class CaptureRegion:
    left: int = 0
    top: int = 0
    width: int = 1280
    height: int = 720


def build_ffmpeg_vaapi_command(
    display: str,
    output_path: Path | str,
    width: int = 1280,
    height: int = 720,
    fps: int = 30,
    vaapi_device: str = "/dev/dri/renderD128",
) -> list[str]:
    """Build hardware-accelerated rolling `ffmpeg -f x11grab` command (Section 5.2)."""
    return [
        "ffmpeg",
        "-y",
        "-f",
        "x11grab",
        "-framerate",
        str(fps),
        "-video_size",
        f"{width}x{height}",
        "-i",
        f"{display}.0",
        "-vaapi_device",
        vaapi_device,
        "-vf",
        "format=nv12,hwupload",
        "-c:v",
        "h264_vaapi",
        str(output_path),
    ]


class MitShmCapturer:
    """Millisecond on-demand Xvfb capture via `python-mss` (MIT-SHM)."""

    def __init__(
        self,
        display: str = ":99",
        grab_fn: Callable[[CaptureRegion], np.ndarray] | None = None,
    ) -> None:
        self.display = display
        self._grab_fn = grab_fn

    def grab_rgb(self, region: CaptureRegion | None = None) -> np.ndarray:
        reg = region or CaptureRegion()
        if self._grab_fn is not None:
            return self._grab_fn(reg)

        try:
            import mss  # Lazy import so offline CI does not require X11 display
        except ImportError as exc:
            raise RuntimeError(
                "python-mss is required for X11 MIT-SHM capture; install optional dependency `pip install .[vision]` or `pip install mss`."
            ) from exc

        monitor = {"left": reg.left, "top": reg.top, "width": reg.width, "height": reg.height}
        with mss.mss(display=self.display) as sct:
            shot = sct.grab(monitor)
            bgra = np.asarray(shot, dtype=np.uint8)
            return bgra[:, :, [2, 1, 0]].copy()

    def save_png(self, out_path: Path, region: CaptureRegion | None = None) -> Path:
        rgb = self.grab_rgb(region=region)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(rgb, mode="RGB").save(out_path)
        return out_path


def compose_4view_contact_sheet(
    views: dict[str, np.ndarray],
    out_path: Path,
    tile_size: tuple[int, int] = (640, 360),
    asset_label: str = "",
) -> Path:
    """Stitch Front / Side / Back / CloseUp studio frames into a labeled 2x2 contact sheet."""
    missing = [v for v in STUDIO_VIEWS if v not in views]
    if missing:
        raise ValueError(f"Missing required studio views: {missing}")

    tw, th = tile_size
    canvas = Image.new("RGB", (tw * 2, th * 2), color=(24, 24, 28))
    draw = ImageDraw.Draw(canvas)

    offsets = {
        "front": (0, 0),
        "side": (tw, 0),
        "back": (0, th),
        "closeup": (tw, th),
    }
    for name in STUDIO_VIEWS:
        img = Image.fromarray(views[name], mode="RGB").resize((tw, th), Image.Resampling.BILINEAR)
        ox, oy = offsets[name]
        canvas.paste(img, (ox, oy))
        tag = f"{name.upper()}" + (f" | {asset_label}" if asset_label else "")
        draw.rectangle([ox + 6, oy + 6, ox + 220, oy + 28], fill=(0, 0, 0))
        draw.text((ox + 12, oy + 11), tag, fill=(255, 255, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)
    return out_path


def capture_4view_studio_sequence(
    capturer: MitShmCapturer,
    trigger_view_fn: Callable[[int], Any],
    out_dir: Path,
    asset_id: str,
    wait_ready_fn: Callable[[int], None] | None = None,
    settle_seconds: float = 0.0,
) -> tuple[dict[str, np.ndarray], Path]:
    """Drive `mt_autotest_studio` through views 0..3, capture frames, and emit 2x2 contact sheet."""
    captured: dict[str, np.ndarray] = {}
    for idx, view_name in enumerate(STUDIO_VIEWS):
        trigger_view_fn(idx)
        if wait_ready_fn is not None:
            wait_ready_fn(idx)
        if settle_seconds > 0:
            time.sleep(settle_seconds)
        captured[view_name] = capturer.grab_rgb()
    sheet_path = out_dir / f"{asset_id}_4view.png"
    compose_4view_contact_sheet(captured, sheet_path, asset_label=asset_id)
    return captured, sheet_path
