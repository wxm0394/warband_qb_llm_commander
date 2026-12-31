"""Launcher-free silent config generator for Native Linux mb_warband_linux.

Writes the three plain-text control files under `$HOME/.mbwarband/`:
- `last_module_warband` (exact case-sensitive Modules/<ModName>, single line, no quotes)
- `language.txt` (`en` for deterministic stress-testing/OCR, `cns` for Chinese QA)
- `rgl_config.txt` (`logic_stress` low-VRAM profile or `studio_visual` high-quality profile)
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ProfileName = Literal["logic_stress", "studio_visual"]

MIN_WIDTH = 640
MIN_HEIGHT = 480
MAX_SAFE_FRAMERATE = 120
_LANG_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,8}$")


@dataclass(frozen=True)
class SilentLaunchConfig:
    module_name: str
    language: str = "en"
    profile: ProfileName = "logic_stress"
    display_width: int = 1280
    display_height: int = 720
    max_framerate: int = 60
    cheat_mode: int = 1

    def validate(self) -> None:
        cleaned = self.module_name.strip()
        if (
            not cleaned
            or cleaned in (".", "..")
            or any(ch in cleaned for ch in ('"', "'", "\n", "\r", "/", "\\"))
        ):
            raise ValueError(
                f"Invalid module_name {self.module_name!r}: must be a bare single-line directory name under Modules/."
            )
        lang = self.language.strip()
        if "\n" in self.language or "\r" in self.language or not _LANG_CODE_RE.fullmatch(lang):
            raise ValueError(f"Invalid language code: {self.language!r}")
        if self.profile not in ("logic_stress", "studio_visual"):
            raise ValueError(f"Unsupported profile: {self.profile!r}")
        if self.display_width < MIN_WIDTH or self.display_height < MIN_HEIGHT:
            raise ValueError(
                f"Resolution {self.display_width}x{self.display_height} violates Warband minimum {MIN_WIDTH}x{MIN_HEIGHT}."
            )
        if not (1 <= self.max_framerate <= MAX_SAFE_FRAMERATE):
            raise ValueError(
                f"max_framerate={self.max_framerate} must be in [1, {MAX_SAFE_FRAMERATE}] to avoid FPS-coupled sensitivity/freeze bugs."
            )

    def render_rgl_config(self) -> str:
        self.validate()
        if self.profile == "studio_visual":
            texture_detail = 100
            render_buffer_size = 64
            use_environment_shadows = 1
            enable_blood = 0
        else:
            # Low-VRAM profile for 32-bit 365-day stress testing (minimizes 4 GiB VmSize growth)
            texture_detail = 70
            render_buffer_size = 15
            use_environment_shadows = 0
            enable_blood = 0

        lines = [
            "first_time = 0",
            "enable_version_check = 0",
            "start_windowed = 1",
            f"display_width = {self.display_width}",
            f"display_height = {self.display_height}",
            "display_bits = 32",
            "antialiasing = 0",
            f"max_framerate = {self.max_framerate}",
            "show_framerate = 0",
            "use_pixel_shaders = 1",
            "use_vertex_shaders = 1",
            "fake_reflections = 0",
            f"use_environment_shadows = {use_environment_shadows}",
            f"texture_detail = {texture_detail}",
            f"render_buffer_size = {render_buffer_size}",
            "use_ondemand_textures = 1",
            "use_ondemand_textures_mt = 0",
            "force_single_threading = 1",
            "disable_sound = 1",
            "disable_music = 1",
            "disable_frequency_variation = 1",
            f"enable_blood = {enable_blood}",
            f"cheat_mode = {1 if self.cheat_mode else 0}",
        ]
        return "\n".join(lines) + "\n"


def write_silent_launch_files(home_dir: Path, cfg: SilentLaunchConfig) -> dict[str, Path]:
    """Materialize `$HOME/.mbwarband/{last_module_warband,language.txt,rgl_config.txt}`."""
    cfg.validate()
    mb_dir = Path(home_dir) / ".mbwarband"
    mb_dir.mkdir(parents=True, exist_ok=True)

    last_module_path = mb_dir / "last_module_warband"
    language_path = mb_dir / "language.txt"
    rgl_config_path = mb_dir / "rgl_config.txt"

    # Strict single-line exact module name (no quotes, no blank lines)
    last_module_path.write_text(cfg.module_name.strip() + "\n", encoding="ascii")
    language_path.write_text(cfg.language.strip() + "\n", encoding="ascii")
    rgl_config_path.write_text(cfg.render_rgl_config(), encoding="ascii")

    return {
        "last_module_warband": last_module_path,
        "language.txt": language_path,
        "rgl_config.txt": rgl_config_path,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate silent launch files for mb_warband_linux.")
    parser.add_argument("--home-dir", type=Path, required=True, help="Isolated container HOME directory.")
    parser.add_argument("--module", required=True, help="Exact case-sensitive module directory name under Modules/.")
    parser.add_argument("--lang", default="en", help="Language code (e.g. en, cns).")
    parser.add_argument(
        "--profile",
        choices=("logic_stress", "studio_visual"),
        default="logic_stress",
        help="Render/memory profile template.",
    )
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--max-fps", type=int, default=60)
    args = parser.parse_args(argv)

    cfg = SilentLaunchConfig(
        module_name=args.module,
        language=args.lang,
        profile=args.profile,
        display_width=args.width,
        display_height=args.height,
        max_framerate=args.max_fps,
    )
    written = write_silent_launch_files(args.home_dir, cfg)
    for name, path in written.items():
        print(f"[config_gen] wrote {name} -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
