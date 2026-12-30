"""9-slot (`sg00.sav`–`sg08.sav`) savegame rotator and X11 F12 quicksave helper.

Implements Blueprint Section 4.3:
- Triggers headless F12 quicksave via `xdotool key F12` against the worker's Xvfb display.
- Confirms `sg00.sav` serialization completion by waiting for file size stability
  (default 1.0s unchanged after modification) to avoid killing the process mid-write.
- Atomically copies `sg00.sav` into a 9-slot external ring buffer (`sg00.sav`..`sg08.sav`)
  plus permanent milestone archives for Days 30 / 90 / 180 / 365.
- Restores any archived snapshot back to `sg00.sav` for cold-restart continuation or replay.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

RING_SLOT_COUNT = 9
MILESTONE_DAYS = (30, 90, 180, 365)


@dataclass(frozen=True)
class RotationResult:
    slot_index: int
    ring_path: Path
    milestone_path: Path | None
    size_bytes: int


def atomic_copy(src: Path, dst: Path) -> Path:
    """Copy `src` to `dst` via temporary file + `os.replace` to prevent torn saves."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    return dst


def wait_for_save_stable(
    save_path: Path,
    prev_mtime_ns: int = -1,
    stable_seconds: float = 1.0,
    timeout_seconds: float = 15.0,
    poll_interval: float = 0.2,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> int:
    """Wait until `save_path` is updated (non-empty) and stays unchanged for `stable_seconds`."""
    deadline = clock_fn() + timeout_seconds
    last_size = -1
    stable_since: float | None = None

    while clock_fn() <= deadline:
        if save_path.is_file():
            st = save_path.stat()
            if st.st_size > 0 and st.st_mtime_ns != prev_mtime_ns:
                now = clock_fn()
                if st.st_size == last_size:
                    if stable_since is None:
                        stable_since = now
                    elif now - stable_since >= stable_seconds:
                        return st.st_size
                else:
                    last_size = st.st_size
                    stable_since = now
        sleep_fn(poll_interval)

    raise TimeoutError(f"Timed out waiting for {save_path} to stabilize within {timeout_seconds}s")


def send_f12_quicksave(
    display: str,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    """Inject F12 quicksave key into the worker's isolated Xvfb display via xdotool."""
    env = dict(os.environ)
    env["DISPLAY"] = display
    runner(["xdotool", "key", "F12"], env=env, check=True, capture_output=True, text=True)


class SavegameRotator:
    """Manages 9-slot ring rotation and permanent milestone archives for Warband saves."""

    def __init__(
        self,
        save_dir: Path,
        archive_dir: Path,
        milestone_days: tuple[int, ...] = MILESTONE_DAYS,
    ) -> None:
        self.save_dir = Path(save_dir)
        self.archive_dir = Path(archive_dir)
        self.ring_dir = self.archive_dir / "ring"
        self.milestones_dir = self.archive_dir / "milestones"
        self.milestone_days = set(milestone_days)
        self._next_slot = 0

    @property
    def quicksave_path(self) -> Path:
        return self.save_dir / "sg00.sav"

    def rotate_from_quicksave(self, game_day: int) -> RotationResult:
        """Archive current `sg00.sav` into next ring slot (`sg00..sg08`) and milestone dir."""
        src = self.quicksave_path
        if not src.is_file() or src.stat().st_size == 0:
            raise FileNotFoundError(f"Missing or empty quicksave: {src}")

        slot_idx = self._next_slot % RING_SLOT_COUNT
        self._next_slot += 1

        ring_dst = atomic_copy(src, self.ring_dir / f"sg{slot_idx:02d}.sav")
        milestone_dst: Path | None = None
        if game_day in self.milestone_days:
            milestone_dst = atomic_copy(src, self.milestones_dir / f"day_{game_day:03d}.sav")

        return RotationResult(
            slot_index=slot_idx,
            ring_path=ring_dst,
            milestone_path=milestone_dst,
            size_bytes=ring_dst.stat().st_size,
        )

    def trigger_and_rotate(
        self,
        display: str,
        game_day: int,
        stable_seconds: float = 1.0,
        timeout_seconds: float = 15.0,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> RotationResult:
        prev_mtime = self.quicksave_path.stat().st_mtime_ns if self.quicksave_path.is_file() else -1
        send_f12_quicksave(display=display, runner=runner)
        wait_for_save_stable(
            self.quicksave_path,
            prev_mtime_ns=prev_mtime,
            stable_seconds=stable_seconds,
            timeout_seconds=timeout_seconds,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        return self.rotate_from_quicksave(game_day=game_day)

    def restore_to_slot0(self, snapshot_path: Path) -> Path:
        """Atomically restore an archived snapshot to `sg00.sav` for cold-restart resume."""
        if not snapshot_path.is_file():
            raise FileNotFoundError(f"Snapshot not found: {snapshot_path}")
        return atomic_copy(snapshot_path, self.quicksave_path)
