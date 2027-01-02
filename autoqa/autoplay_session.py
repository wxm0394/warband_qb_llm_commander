"""Unattended Autoplay UI Driver, Session Recorder & AI Policy Hook for Warband AutoQA.

Bridges the gap between headless container launch and full unattended AI playtesting:
  1. `XdotoolUiDriver`: drives main-menu "Load Game" into a baseline save slot (`sg00.sav`)
     and advances/exits blocking NPC dialog windows via X11 `xdotool`.
  2. `SessionRecorder`: continuously logs IPC telemetry to `telemetry.jsonl`, runs periodic
     Stage 1/2 CV + red-text OCR checks on captured frames, archives anomaly screenshots,
     and at session end parses `rgl_log.txt` + synthesizes `bug_ticket.json` & `session_report.json`.
  3. `AutoplaySessionRunner`: orchestrates bootstrap -> tick loop -> optional LLM/AI policy
     command injection (`POST /enqueue`) -> final report synthesis.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx
import numpy as np
from PIL import Image

from .bug_ticket import BugTicket, synthesize_bug_ticket
from .ipc_controller import AutoQACommand
from .sourcemap import ResolvedLogEntry, load_opcode_table, resolve_rgl_log
from .static_audit import AuditFinding
from .visual_funnel import VisualFinding, analyze_frame_pixels, run_hud_ocr_check

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UiLayoutCoords:
    """Normalized (0..1) click coordinates for 1280x720 Native Warband menus & dialogs."""

    main_menu_load_game: tuple[float, float] = (0.50, 0.56)
    save_slot_first: tuple[float, float] = (0.50, 0.28)
    save_slot_step_y: float = 0.08
    load_confirm_button: tuple[float, float] = (0.64, 0.84)
    dialog_continue_area: tuple[float, float] = (0.50, 0.86)
    dialog_first_option: tuple[float, float] = (0.35, 0.72)


class XdotoolUiDriver:
    """Headless X11 mouse/keyboard driver for main menu save loading and dialog progression."""

    def __init__(
        self,
        display: str = ":99",
        screen_width: int = 1280,
        screen_height: int = 720,
        coords: UiLayoutCoords | None = None,
        runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.display = display
        self.screen_width = screen_width
        self.screen_height = screen_height
        self.coords = coords or UiLayoutCoords()
        self.runner = runner
        self.sleep_fn = sleep_fn

    def _run_xdotool(self, *args: str) -> subprocess.CompletedProcess[Any]:
        env = dict(os.environ, DISPLAY=self.display)
        return self.runner(
            ["xdotool", *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def click_normalized(self, nx: float, ny: float, button: int = 1) -> subprocess.CompletedProcess[Any]:
        x = max(0, min(self.screen_width - 1, int(round(nx * self.screen_width))))
        y = max(0, min(self.screen_height - 1, int(round(ny * self.screen_height))))
        return self._run_xdotool("mousemove", "--sync", str(x), str(y), "click", str(button))

    def press_key(self, key: str) -> subprocess.CompletedProcess[Any]:
        return self._run_xdotool("key", "--clearmodifiers", key)

    def load_saved_game(self, slot_index: int = 0, step_delay_s: float = 0.8) -> None:
        """Click Main Menu -> Load Game -> select slot -> confirm Load."""
        idx = max(0, min(8, int(slot_index)))
        self.click_normalized(*self.coords.main_menu_load_game)
        self.sleep_fn(step_delay_s)
        slot_x, slot_y0 = self.coords.save_slot_first
        slot_y = min(0.80, slot_y0 + idx * self.coords.save_slot_step_y)
        self.click_normalized(slot_x, slot_y)
        self.sleep_fn(step_delay_s * 0.5)
        self.click_normalized(*self.coords.load_confirm_button)
        self.sleep_fn(step_delay_s)

    def advance_dialog(self, max_clicks: int = 4, step_delay_s: float = 0.35) -> None:
        """Click dialog continuation and first reply option to prevent modal stalls."""
        for _ in range(max(1, max_clicks)):
            self.click_normalized(*self.coords.dialog_continue_area)
            self.sleep_fn(step_delay_s)
            self.click_normalized(*self.coords.dialog_first_option)
            self.sleep_fn(step_delay_s)


@dataclass
class SessionReport:
    mod_name: str
    session_dir: str
    telemetry_samples: int
    max_day_reached: int
    script_errors_found: int
    visual_findings_count: int
    crash_classification: str
    bug_ticket_id: str | None = None
    bug_ticket_path: str | None = None
    telemetry_log_path: str = ""
    visual_log_path: str = ""
    saved_anomaly_frames: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SessionRecorder:
    """Persists playtest telemetry, CV/OCR visual findings, anomaly frames, and final BugTicket."""

    def __init__(self, session_dir: Path, clock_fn: Callable[[], float] = time.time) -> None:
        self.session_dir = Path(session_dir)
        self.frames_dir = self.session_dir / "frames"
        self.telemetry_log = self.session_dir / "telemetry.jsonl"
        self.visual_log = self.session_dir / "visual_findings.jsonl"
        self.clock_fn = clock_fn

        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.frames_dir.mkdir(parents=True, exist_ok=True)

        self._last_sig: tuple[Any, ...] | None = None
        self.telemetry_samples: int = 0
        self.max_day_reached: int = 0
        self.visual_findings: list[VisualFinding] = []
        self.saved_anomaly_frames: list[str] = []
        self._frame_seq: int = 0

    def record_telemetry_event(self, status_payload: dict[str, Any]) -> bool:
        """Append changed IPC `/status` telemetry snapshot to `telemetry.jsonl`."""
        telemetry = status_payload.get("telemetry")
        if not isinstance(telemetry, dict):
            return False
        hb_count = status_payload.get("heartbeat_count")
        day = int(telemetry.get("day", 0))
        sig = (
            hb_count,
            day,
            telemetry.get("hour"),
            telemetry.get("active_parties"),
            telemetry.get("player_hp"),
            telemetry.get("state"),
        )
        if sig == self._last_sig:
            return False
        self._last_sig = sig
        self.telemetry_samples += 1
        self.max_day_reached = max(self.max_day_reached, day)

        record = {
            "ts": round(self.clock_fn(), 3),
            "heartbeat_count": hb_count,
            "telemetry": telemetry,
        }
        with self.telemetry_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True

    def sample_frame_and_audit(
        self,
        rgb: np.ndarray,
        prev_rgb: np.ndarray | None = None,
        studio_mode: bool = False,
        expect_menu_text: bool = False,
        ocr_fn: Callable[[np.ndarray], str] | None = None,
    ) -> list[VisualFinding]:
        """Run Stage 1 CV + Stage 2 OCR checks on a captured RGB frame and persist any anomalies."""
        self._frame_seq += 1
        findings = analyze_frame_pixels(rgb, prev_rgb=prev_rgb, studio_mode=studio_mode)
        findings.extend(run_hud_ocr_check(rgb, expect_menu_text=expect_menu_text, ocr_fn=ocr_fn))

        if findings:
            primary_code = findings[0].code.lower()
            frame_path = self.frames_dir / f"anomaly_{self._frame_seq:04d}_{primary_code}.png"
            Image.fromarray(rgb.astype(np.uint8)).save(frame_path)
            self.saved_anomaly_frames.append(str(frame_path))
            with self.visual_log.open("a", encoding="utf-8") as fh:
                for f in findings:
                    self.visual_findings.append(f)
                    entry = {
                        "ts": round(self.clock_fn(), 3),
                        "frame_seq": self._frame_seq,
                        "frame_path": str(frame_path),
                        **asdict(f),
                    }
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return findings

    def finalize_report(
        self,
        mod_name: str,
        rgl_log_path: Path | None = None,
        sourcemap_path: Path | None = None,
        header_operations_path: Path | None = None,
        static_findings: list[AuditFinding] | None = None,
        crash_classification: str = "HEALTHY",
        backtrace_path: str = "",
        repro_snapshot: str = "",
    ) -> tuple[SessionReport, BugTicket | None]:
        """Parse `rgl_log.txt`, synthesize `BugTicket` if defects exist, and write `session_report.json`."""
        log_entries: list[ResolvedLogEntry] = []
        if rgl_log_path is not None and rgl_log_path.is_file():
            smap = (
                json.loads(sourcemap_path.read_text(encoding="utf-8"))
                if sourcemap_path is not None and sourcemap_path.is_file()
                else None
            )
            opcodes = load_opcode_table(header_operations_path) if header_operations_path else None
            log_entries = resolve_rgl_log(
                rgl_log_path.read_text(encoding="utf-8", errors="replace"),
                smap,
                opcodes,
            )

        statics = static_findings or []
        has_defect = bool(
            (crash_classification and crash_classification != "HEALTHY")
            or log_entries
            or any(f.severity == "ERROR" for f in statics)
            or self.visual_findings
        )

        ticket: BugTicket | None = None
        ticket_path: Path | None = None
        if has_defect:
            ticket = synthesize_bug_ticket(
                mod_name=mod_name,
                log_entries=log_entries,
                static_findings=statics,
                crash_classification=crash_classification if crash_classification != "HEALTHY" else None,
                backtrace_path=backtrace_path,
                visual_findings=self.visual_findings,
                repro_snapshot=repro_snapshot,
            )
            ticket_path = self.session_dir / "bug_ticket.json"
            ticket_path.write_text(ticket.model_dump_json(indent=2) + "\n", encoding="utf-8")

        report = SessionReport(
            mod_name=mod_name,
            session_dir=str(self.session_dir),
            telemetry_samples=self.telemetry_samples,
            max_day_reached=self.max_day_reached,
            script_errors_found=len(log_entries),
            visual_findings_count=len(self.visual_findings),
            crash_classification=crash_classification or "HEALTHY",
            bug_ticket_id=ticket.ticket_id if ticket else None,
            bug_ticket_path=str(ticket_path) if ticket_path else None,
            telemetry_log_path=str(self.telemetry_log),
            visual_log_path=str(self.visual_log),
            saved_anomaly_frames=list(self.saved_anomaly_frames),
        )
        (self.session_dir / "session_report.json").write_text(
            json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return report, ticket


class AutoplaySessionRunner:
    """Orchestrates unattended menu bootstrap, telemetry/visual recording, and optional AI policy."""

    def __init__(
        self,
        ipc_base_url: str,
        ui_driver: XdotoolUiDriver,
        recorder: SessionRecorder,
        policy_fn: Callable[[dict[str, Any], list[VisualFinding]], AutoQACommand | None] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.ipc_base_url = ipc_base_url.rstrip("/")
        self.ui_driver = ui_driver
        self.recorder = recorder
        self.policy_fn = policy_fn
        self.transport = transport
        self._prev_frame: np.ndarray | None = None

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=5.0, transport=self.transport)

    def fetch_status(self, client: httpx.Client) -> dict[str, Any] | None:
        try:
            resp = client.get(f"{self.ipc_base_url}/status")
            if resp.status_code == 200:
                return dict(resp.json())
        except Exception as exc:
            logger.warning("IPC /status poll failed: %s", exc)
        return None

    def bootstrap_to_overworld(
        self,
        slot_index: int = 0,
        max_attempts: int = 3,
        wait_between_s: float = 3.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> bool:
        """Click through main menu Load Game until IPC controller sees first overworld heartbeat."""
        with self._client() as client:
            for _ in range(max(1, max_attempts)):
                status = self.fetch_status(client)
                if status and int(status.get("heartbeat_count") or 0) > 0:
                    return True
                self.ui_driver.load_saved_game(slot_index=slot_index)
                sleep_fn(wait_between_s)
                status = self.fetch_status(client)
                if status and int(status.get("heartbeat_count") or 0) > 0:
                    return True
        return False

    def step_once(
        self,
        frame_rgb: np.ndarray | None = None,
        ocr_fn: Callable[[np.ndarray], str] | None = None,
    ) -> dict[str, Any]:
        """Execute one playtest monitoring & AI-policy step."""
        with self._client() as client:
            status = self.fetch_status(client) or {}
            logged = self.recorder.record_telemetry_event(status)

            telemetry = status.get("telemetry") if isinstance(status.get("telemetry"), dict) else {}
            dialog_advanced = False
            if telemetry.get("in_dialog") or telemetry.get("state") == "dialog":
                self.ui_driver.advance_dialog()
                dialog_advanced = True

            findings: list[VisualFinding] = []
            if frame_rgb is not None:
                findings = self.recorder.sample_frame_and_audit(
                    frame_rgb,
                    prev_rgb=self._prev_frame,
                    ocr_fn=ocr_fn,
                )
                self._prev_frame = frame_rgb

            enqueued_cmd: dict[str, Any] | None = None
            if self.policy_fn is not None and status:
                cmd = self.policy_fn(status, findings)
                if cmd is not None:
                    resp = client.post(
                        f"{self.ipc_base_url}/enqueue",
                        json={"commands": [cmd.model_dump()]},
                    )
                    resp.raise_for_status()
                    enqueued_cmd = cmd.model_dump()

            return {
                "telemetry_logged": logged,
                "dialog_advanced": dialog_advanced,
                "visual_findings": len(findings),
                "enqueued_command": enqueued_cmd,
            }
