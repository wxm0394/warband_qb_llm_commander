"""Container process supervisor wiring MemoryCircuitBreaker, SavegameRotator, and HeartbeatWatchdog.

Launches 32-bit `mb_warband_linux` (directly or under `vglrun -d egl`), polls the local
IPC controller `/status` endpoint, and enforces:
  - VmSize >= 2.6 GiB or >= 30 in-game days -> F12 quicksave + savegame rotation + clean restart
  - >= 30s heartbeat silence (after startup grace) -> screenshot + `gdb -batch -p <pid>` + SIGABRT
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

from .memory_guard import MemoryCircuitBreaker, read_process_vmsize_gib
from .save_rotator import SavegameRotator, send_f12_quicksave, wait_for_save_stable
from .studio_capture import MitShmCapturer
from .watchdog import HeartbeatWatchdog, WatchdogReport

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SupervisorConfig:
    warband_dir: Path
    module_name: str = "Native"
    warband_home: Path = Path("/var/lib/warband-home")
    artifacts_dir: Path = Path("/var/lib/autoqa-artifacts")
    ipc_base_url: str = "http://127.0.0.1:8090"
    use_vgl: bool = False
    vgl_display: str = "egl"
    display: str = ":99"
    vm_limit_gib: float = 2.6
    max_days_per_process: int = 30
    heartbeat_timeout_s: float = 30.0
    startup_grace_s: float = 45.0
    poll_interval_s: float = 2.0
    max_restarts: int = 20
    save_dir: Path | None = None

    @classmethod
    def from_env(cls) -> "SupervisorConfig":
        port = os.environ.get("AUTOQA_IPC_PORT", "8090")
        save_dir_env = os.environ.get("WARBAND_SAVE_DIR", "").strip()
        return cls(
            warband_dir=Path(os.environ.get("WARBAND_DIR", "/opt/warband")),
            module_name=os.environ.get("WARBAND_MODULE", "Native"),
            warband_home=Path(os.environ.get("WARBAND_HOME", os.environ.get("HOME", "/var/lib/warband-home"))),
            artifacts_dir=Path(os.environ.get("AUTOQA_ARTIFACTS_DIR", "/var/lib/autoqa-artifacts")),
            ipc_base_url=os.environ.get("AUTOQA_IPC_URL", f"http://127.0.0.1:{port}"),
            use_vgl=os.environ.get("AUTOQA_USE_VGL", "0") == "1",
            vgl_display=os.environ.get("VGL_DISPLAY", "egl"),
            display=os.environ.get("DISPLAY", ":99"),
            vm_limit_gib=float(os.environ.get("AUTOQA_VM_LIMIT_GIB", "2.6")),
            max_days_per_process=int(os.environ.get("AUTOQA_MAX_DAYS_PER_PROCESS", "30")),
            heartbeat_timeout_s=float(os.environ.get("AUTOQA_HEARTBEAT_TIMEOUT_S", "30")),
            startup_grace_s=float(os.environ.get("AUTOQA_STARTUP_GRACE_S", "45")),
            poll_interval_s=float(os.environ.get("AUTOQA_POLL_INTERVAL_S", "2")),
            max_restarts=int(os.environ.get("AUTOQA_MAX_RESTARTS", "20")),
            save_dir=Path(save_dir_env) if save_dir_env else None,
        )


def build_launch_command(cfg: SupervisorConfig) -> list[str]:
    binary = str(cfg.warband_dir / "mb_warband_linux")
    if cfg.use_vgl:
        return ["vglrun", "-d", cfg.vgl_display, binary]
    return [binary]


class WarbandProcessSupervisor:
    """Supervises a live `mb_warband_linux` process with memory/save/watchdog guards."""

    def __init__(
        self,
        cfg: SupervisorConfig,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg = cfg
        self.clock_fn = clock_fn
        self.breaker = MemoryCircuitBreaker(
            vm_limit_gib=cfg.vm_limit_gib,
            max_days_per_process=cfg.max_days_per_process,
        )
        self.watchdog = HeartbeatWatchdog(
            timeout_seconds=cfg.heartbeat_timeout_s,
            clock_fn=clock_fn,
        )
        save_dir = cfg.save_dir or (cfg.warband_home / ".mbwarband" / "Savegames" / cfg.module_name)
        archive_dir = cfg.artifacts_dir / "save_snapshots" / cfg.module_name
        self.rotator = SavegameRotator(save_dir=save_dir, archive_dir=archive_dir)
        self._last_seen_day = 0
        self._last_heartbeat_count: int = 0
        self._last_telemetry_sig: tuple[Any, ...] | None = None
        self._started_at = clock_fn()


    def _capture_screen_png(self, out_path: Path) -> Path | None:
        try:
            capturer = MitShmCapturer()
            return capturer.grab_to_png(out_path)
        except Exception:
            return None

    def fetch_ipc_status(self, client: httpx.Client | None = None) -> dict[str, Any] | None:
        try:
            if client is not None:
                resp = client.get(f"{self.cfg.ipc_base_url.rstrip('/')}/status")
            else:
                resp = httpx.get(f"{self.cfg.ipc_base_url.rstrip('/')}/status", timeout=2.0)
            if resp.status_code == 200:
                return dict(resp.json())
        except Exception:
            return None
        return None

    def poll_once(
        self,
        pid: int,
        ipc_status: dict[str, Any] | None = None,
        vm_size_gib: float | None = None,
        f12_fn: Callable[..., Any] = send_f12_quicksave,
        capture_fn: Callable[[Path], Path | None] | None = None,
        gdb_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        kill_fn: Callable[[int, int], None] = os.kill,
        save_wait_timeout_s: float = 15.0,
    ) -> dict[str, Any]:
        """Run one supervision tick; returns action dict (`CONTINUE`, `CIRCUIT_RESTART`, `WATCHDOG_ABORT`)."""
        if ipc_status:
            telemetry = ipc_status.get("telemetry") or {}
            if "heartbeat_count" in ipc_status and ipc_status["heartbeat_count"] is not None:
                hb_count = int(ipc_status["heartbeat_count"])
                if hb_count > self._last_heartbeat_count:
                    self._last_heartbeat_count = hb_count
                    if isinstance(telemetry, dict) and "day" in telemetry:
                        day = int(telemetry.get("day", self._last_seen_day))
                        self._last_seen_day = max(self._last_seen_day, day)
                    self.watchdog.record_heartbeat(self._last_seen_day)
            elif isinstance(telemetry, dict) and telemetry:
                sig = (
                    telemetry.get("day"),
                    telemetry.get("state"),
                    telemetry.get("x"),
                    telemetry.get("y"),
                    telemetry.get("hp"),
                    telemetry.get("hour"),
                )
                if sig != self._last_telemetry_sig:
                    self._last_telemetry_sig = sig
                    day = int(telemetry.get("day", self._last_seen_day))
                    self._last_seen_day = max(self._last_seen_day, day)
                    self.watchdog.record_heartbeat(self._last_seen_day)

        vm = vm_size_gib if vm_size_gib is not None else read_process_vmsize_gib(pid)
        decision = self.breaker.evaluate(current_day=self._last_seen_day, vm_size_gib=vm)
        if decision.should_restart:
            prev_mtime = (
                self.rotator.quicksave_path.stat().st_mtime_ns
                if self.rotator.quicksave_path.is_file()
                else -1
            )
            try:
                f12_fn(display=self.cfg.display)
            except Exception as exc:
                logger.warning("F12 quicksave trigger failed on display %s: %s", self.cfg.display, exc)
            try:
                if hasattr(self.rotator, "wait_for_save_stable"):
                    self.rotator.wait_for_save_stable(timeout_s=save_wait_timeout_s)
                elif self.rotator.quicksave_path.parent.is_dir():
                    wait_for_save_stable(
                        self.rotator.quicksave_path,
                        prev_mtime_ns=prev_mtime,
                        timeout_seconds=save_wait_timeout_s,
                    )
            except Exception as exc:
                logger.warning(
                    "Waiting for quicksave %s to stabilize failed: %s",
                    self.rotator.quicksave_path,
                    exc,
                )
            try:
                if hasattr(self.rotator, "rotate_latest_quicksave"):
                    self.rotator.rotate_latest_quicksave(game_day=self._last_seen_day)
                else:
                    self.rotator.rotate_from_quicksave(game_day=self._last_seen_day)
            except Exception as exc:
                logger.warning(
                    "Savegame rotation failed for %s (day=%s): %s",
                    self.rotator.quicksave_path,
                    self._last_seen_day,
                    exc,
                )
            self.breaker.record_restart(self._last_seen_day)
            try:
                kill_fn(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            return {
                "action": "CIRCUIT_RESTART",
                "reason": decision.reason,
                "day": self._last_seen_day,
                "vm_size_gib": vm,
            }

        # Enforce heartbeat watchdog only after initial startup grace period
        if (self.clock_fn() - self._started_at) >= self.cfg.startup_grace_s:
            report: WatchdogReport = self.watchdog.check_and_handle(
                pid=pid,
                forensics_dir=self.cfg.artifacts_dir / "forensics",
                capture_screenshot_fn=capture_fn,
                gdb_runner=gdb_runner,
                kill_fn=kill_fn,
            )
            if report.triggered:
                summary_path = self.cfg.artifacts_dir / "forensics" / f"watchdog_pid_{pid}.json"
                summary_path.parent.mkdir(parents=True, exist_ok=True)
                summary_path.write_text(
                    json.dumps(
                        {
                            "classification": report.classification,
                            "seconds_silent": report.seconds_silent,
                            "day": self._last_seen_day,
                            "screenshot": str(report.screenshot_path) if report.screenshot_path else "",
                            "backtrace": str(report.backtrace_path) if report.backtrace_path else "",
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                return {
                    "action": "WATCHDOG_ABORT",
                    "classification": report.classification,
                    "backtrace_path": str(report.backtrace_path) if report.backtrace_path else "",
                }

        return {"action": "CONTINUE", "day": self._last_seen_day, "vm_size_gib": vm}

    def run_forever(self) -> int:
        cmd = build_launch_command(self.cfg)
        restarts = 0
        stop_requested = False
        active_proc: subprocess.Popen[bytes] | None = None

        def _handle_stop(signum: int, _frame: Any) -> None:
            nonlocal stop_requested
            stop_requested = True
            logger.info("Supervisor received signal %s; forwarding SIGTERM to child process.", signum)
            if active_proc is not None and active_proc.poll() is None:
                try:
                    active_proc.terminate()
                except ProcessLookupError:
                    pass

        prev_sigterm = signal.signal(signal.SIGTERM, _handle_stop)
        prev_sigint = signal.signal(signal.SIGINT, _handle_stop)
        try:
            with httpx.Client(timeout=2.0) as client:
                while not stop_requested and restarts <= self.cfg.max_restarts:
                    self._started_at = self.clock_fn()
                    self.watchdog.record_heartbeat(self._last_seen_day)
                    active_proc = subprocess.Popen(cmd, cwd=str(self.cfg.warband_dir))
                    forced_restart = False
                    while active_proc.poll() is None:
                        if stop_requested:
                            try:
                                active_proc.terminate()
                                active_proc.wait(timeout=10.0)
                            except subprocess.TimeoutExpired:
                                active_proc.kill()
                            break
                        status = self.fetch_ipc_status(client=client)
                        outcome = self.poll_once(
                            pid=active_proc.pid,
                            ipc_status=status,
                            capture_fn=self._capture_screen_png,
                        )
                        if outcome["action"] in ("CIRCUIT_RESTART", "WATCHDOG_ABORT"):
                            forced_restart = True
                            try:
                                active_proc.wait(timeout=10.0)
                            except subprocess.TimeoutExpired:
                                active_proc.kill()
                            break
                        time.sleep(self.cfg.poll_interval_s)

                    if stop_requested:
                        return 0
                    if not forced_restart and active_proc.returncode == 0:
                        return 0
                    restarts += 1
        finally:
            signal.signal(signal.SIGTERM, prev_sigterm)
            signal.signal(signal.SIGINT, prev_sigint)
        return 1


def main() -> int:
    cfg = SupervisorConfig.from_env()
    return WarbandProcessSupervisor(cfg).run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
