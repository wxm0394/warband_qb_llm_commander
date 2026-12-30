"""Native Linux `gdb --batch` crash forensics and 30-second heartbeat watchdog.

Implements Blueprint Section 6.1:
- Non-interactive `gdb --batch` wrappers for live launch, live hang attach (`-p <pid>`),
  and offline core-dump backtrace extraction.
- Stripped 32-bit backtrace triage (`ENGINE_NULL_DEREF`, `OPENGL_MESA_DRIVER`,
  `EXTERNAL_LIB_FMOD_CURL`, `GLIBC_HEAP_CORRUPTION`, `HANG_OR_MODAL_BLOCK`).
- 30-second heartbeat watchdog executing the 3-step freeze capture sequence:
    1) Capture current Xvfb screen (to catch blocking RGL/SDL modal dialogs)
    2) Attach `gdb -batch -p <pid> -ex "thread apply all bt"`
    3) Send `SIGABRT` to produce core dump and classify as `HANG_OR_MODAL_BLOCK`
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


def build_gdb_run_command(binary_path: Path | str) -> list[str]:
    """Build non-interactive `gdb --batch` launch command from Blueprint Section 6.1."""
    return [
        "gdb",
        "-batch",
        "-ex",
        "set pagination off",
        "-ex",
        "handle SIGPIPE nostop noprint pass",
        "-ex",
        "run",
        "-ex",
        "echo === CRASH BACKTRACE ===\\n",
        "-ex",
        "thread apply all bt",
        "-ex",
        "info registers",
        "-ex",
        "info sharedlibrary",
        "-ex",
        "quit",
        "--args",
        str(binary_path),
    ]


def build_gdb_attach_command(pid: int) -> list[str]:
    """Build `gdb -batch -p <pid>` hang/deadlock backtrace capture command."""
    return [
        "gdb",
        "-batch",
        "-p",
        str(pid),
        "-ex",
        "set pagination off",
        "-ex",
        "thread apply all bt",
        "-ex",
        "info sharedlibrary",
        "-ex",
        "detach",
        "-ex",
        "quit",
    ]


def build_gdb_core_command(binary_path: Path | str, core_path: Path | str) -> list[str]:
    """Build offline core-dump backtrace extraction command."""
    return [
        "gdb",
        "-batch",
        str(binary_path),
        str(core_path),
        "-ex",
        "set pagination off",
        "-ex",
        "thread apply all bt",
        "-ex",
        "info registers",
        "-ex",
        "info sharedlibrary",
        "-ex",
        "quit",
    ]


def classify_crash_backtrace(backtrace_text: str) -> str:
    """Triage stripped 32-bit `mb_warband_linux` GDB backtrace into root-cause bucket."""
    low = backtrace_text.lower()
    if "malloc_consolidate" in low or "unaligned fastbin chunk" in low or "corrupted size vs. prev_size" in low:
        return "GLIBC_HEAP_CORRUPTION"
    if any(tok in low for tok in ("libfmodex", "libcurl", "libasound", "sdlhotplugalsa")):
        return "EXTERNAL_LIB_FMOD_CURL"
    if any(tok in low for tok in ("libgl", "mesa", "llvmpipe", "radeonsi", "nvidia", "libvglfaker", "dri")):
        return "OPENGL_MESA_DRIVER"
    if any(tok in low for tok in ("mb_warband_linux", "sigsegv", "0x00000000")):
        return "ENGINE_NULL_DEREF"
    return "UNKNOWN_CRASH"


@dataclass(frozen=True)
class WatchdogReport:
    triggered: bool
    classification: str
    seconds_silent: float
    screenshot_path: Path | None = None
    backtrace_path: Path | None = None
    signal_sent: int | None = None


class HeartbeatWatchdog:
    """Monitors worker HTTP heartbeat and captures 3-step forensic dump on 30s stall."""

    def __init__(
        self,
        timeout_seconds: float = 30.0,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.clock_fn = clock_fn
        self.last_heartbeat_at: float = clock_fn()
        self.last_game_day: int = 0

    def record_heartbeat(self, game_day: int) -> None:
        self.last_heartbeat_at = self.clock_fn()
        self.last_game_day = game_day

    def seconds_since_heartbeat(self) -> float:
        return max(0.0, self.clock_fn() - self.last_heartbeat_at)

    def check_and_handle(
        self,
        pid: int,
        forensics_dir: Path,
        capture_screenshot_fn: Callable[[Path], Path | None] | None = None,
        gdb_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        kill_fn: Callable[[int, int], None] = os.kill,
    ) -> WatchdogReport:
        silent = self.seconds_since_heartbeat()
        if silent < self.timeout_seconds:
            return WatchdogReport(
                triggered=False,
                classification="HEALTHY",
                seconds_silent=silent,
            )

        forensics_dir.mkdir(parents=True, exist_ok=True)

        # Step 1: Capture current Xvfb frame to catch blocking RGL/SDL modal popups
        screenshot_path: Path | None = None
        if capture_screenshot_fn is not None:
            screenshot_path = capture_screenshot_fn(forensics_dir / f"hang_pid_{pid}.png")

        # Step 2: Attach gdb -batch -p <pid> to grab hang/infinite-loop callstack
        bt_path = forensics_dir / f"hang_pid_{pid}_bt.txt"
        cmd = build_gdb_attach_command(pid)
        proc = gdb_runner(cmd, capture_output=True, text=True, check=False)
        bt_text = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        bt_path.write_text(bt_text, encoding="utf-8")

        # Step 3: Send SIGABRT to force core dump & terminate stalled worker
        kill_fn(pid, signal.SIGABRT)

        return WatchdogReport(
            triggered=True,
            classification="HANG_OR_MODAL_BLOCK",
            seconds_silent=silent,
            screenshot_path=screenshot_path,
            backtrace_path=bt_path,
            signal_sent=int(signal.SIGABRT),
        )
