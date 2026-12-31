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
import tempfile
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
    """Copy `src` to `dst` via unique temp file + fsync + `os.replace` to prevent torn saves."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dst.parent,
            prefix=f".{dst.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            with src.open("rb") as src_file:
                shutil.copyfileobj(src_file, tmp_file)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        shutil.copystat(src, tmp_path)
        os.replace(tmp_path, dst)
        return dst
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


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


def _run_xdotool(
    runner: Callable[..., subprocess.CompletedProcess[str]],
    cmd: list[str],
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    try:
        return runner(cmd, env=env, check=True, capture_output=True, text=True, timeout=10)
    except TypeError:
        return runner(cmd, env=env, check=True, capture_output=True, text=True)


def send_f12_quicksave(
    display: str,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    """Inject F12 quicksave key into the worker's isolated Xvfb display via xdotool."""
    env = dict(os.environ)
    env["DISPLAY"] = display
    focused_cmd = [
        "xdotool",
        "search",
        "--onlyvisible",
        "--name",
        "Mount&Blade",
        "windowactivate",
        "--sync",
        "key",
        "--clearmodifiers",
        "F12",
    ]
    try:
        res = _run_xdotool(runner, focused_cmd, env)
        if getattr(res, "returncode", 0) != 0:
            _run_xdotool(runner, ["xdotool", "key", "F12"], env)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        _run_xdotool(runner, ["xdotool", "key", "F12"], env)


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
        self._cursor_path = self.ring_dir / ".slot_cursor"
        self._next_slot = self._load_next_slot()

    def _load_next_slot(self) -> int:
        if self._cursor_path.is_file():
            try:
                raw = self._cursor_path.read_text(encoding="utf-8").strip()
                parsed = int(raw)
                if parsed >= 0:
                    return parsed % RING_SLOT_COUNT
            except (ValueError, OSError):
                pass

        latest_slot: int | None = None
        latest_mtime_ns = -1
        for idx in range(RING_SLOT_COUNT):
            candidate = self.ring_dir / f"sg{idx:02d}.sav"
            if candidate.is_file():
                try:
                    mtime_ns = candidate.stat().st_mtime_ns
                except OSError:
                    continue
                if mtime_ns >= latest_mtime_ns:
                    latest_mtime_ns = mtime_ns
                    latest_slot = idx
        if latest_slot is not None:
            return (latest_slot + 1) % RING_SLOT_COUNT
        return 0

    def _save_next_slot(self) -> None:
        self.ring_dir.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.ring_dir,
                prefix=".slot_cursor.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(f"{self._next_slot % RING_SLOT_COUNT}\n")
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self._cursor_path)
        except BaseException:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    @property
    def quicksave_path(self) -> Path:
        return self.save_dir / "sg00.sav"

    def rotate_from_quicksave(self, game_day: int) -> RotationResult:
        """Archive current `sg00.sav` into next ring slot (`sg00..sg08`) and milestone dir."""
        src = self.quicksave_path
        if not src.is_file() or src.stat().st_size == 0:
            raise FileNotFoundError(f"Missing or empty quicksave: {src}")

        slot_idx = self._next_slot % RING_SLOT_COUNT
        ring_dst = atomic_copy(src, self.ring_dir / f"sg{slot_idx:02d}.sav")
        self._next_slot = (slot_idx + 1) % RING_SLOT_COUNT
        self._save_next_slot()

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
