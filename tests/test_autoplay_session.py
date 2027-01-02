"""Offline unit tests for autoqa/autoplay_session.py (UI driver, recorder, AI policy hook, CLI)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import numpy as np

from autoqa.autoplay_session import (
    AutoplaySessionRunner,
    SessionRecorder,
    XdotoolUiDriver,
)
from autoqa.cli import main as cli_main
from autoqa.ipc_controller import AutoQACmd, AutoQACommand


def test_xdotool_ui_driver_load_save_and_advance_dialog() -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    driver = XdotoolUiDriver(display=":99", screen_width=1280, screen_height=720, runner=fake_run, sleep_fn=lambda _s: None)
    driver.load_saved_game(slot_index=2, step_delay_s=0.0)
    assert len(calls) == 3
    assert calls[0][:4] == ["xdotool", "mousemove", "--sync", "640"]
    assert calls[1][0] == "xdotool"
    assert calls[2][-2:] == ["click", "1"]

    calls.clear()
    driver.advance_dialog(max_clicks=2, step_delay_s=0.0)
    assert len(calls) == 4


def test_session_recorder_telemetry_visual_and_finalize_bug_ticket(tmp_path: Path) -> None:
    rec = SessionRecorder(tmp_path / "session_01", clock_fn=lambda: 1700000000.0)

    # Deduplicates identical telemetry signature
    status = {"heartbeat_count": 1, "telemetry": {"day": 15, "hour": 6, "active_parties": 120, "player_hp": 100}}
    assert rec.record_telemetry_event(status) is True
    assert rec.record_telemetry_event(status) is False

    status2 = {"heartbeat_count": 2, "telemetry": {"day": 30, "hour": 12, "active_parties": 118, "player_hp": 95}}
    assert rec.record_telemetry_event(status2) is True
    assert rec.telemetry_samples == 2
    assert rec.max_day_reached == 30

    # Sample a full-black anomaly frame -> Stage 1 BLACK_SCREEN + PNG saved + JSONL logged
    black_frame = np.zeros((120, 160, 3), dtype=np.uint8)
    findings = rec.sample_frame_and_audit(black_frame)
    assert any(f.code == "BLACK_SCREEN" for f in findings)
    assert len(rec.saved_anomaly_frames) == 1
    assert Path(rec.saved_anomaly_frames[0]).is_file()

    # Write mock rgl_log.txt with a SCRIPT ERROR
    rgl_log = tmp_path / "rgl_log.txt"
    rgl_log.write_text(
        "SCRIPT ERROR ON OPCODE 1615: Invalid Party ID: -1; LINE NO: 4:\n"
        "At script: cf_check_hero.\n",
        encoding="utf-8",
    )

    report, ticket = rec.finalize_report(mod_name="Native", rgl_log_path=rgl_log, repro_snapshot="sg01.sav")
    assert report.telemetry_samples == 2
    assert report.max_day_reached == 30
    assert report.script_errors_found == 1
    assert report.visual_findings_count >= 1
    assert ticket is not None
    assert ticket.category == "SCRIPT_ERROR"
    assert (tmp_path / "session_01" / "session_report.json").is_file()
    assert (tmp_path / "session_01" / "bug_ticket.json").is_file()


def test_autoplay_runner_bootstrap_dialog_and_ai_policy_enqueue(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    enqueued_payloads: list[dict] = []
    hb = [0]

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        hb[0] += 1  # Simulate save load succeeding and engine starting heartbeats
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/status":
            return httpx.Response(
                200,
                json={
                    "heartbeat_count": hb[0],
                    "telemetry": {"day": 45, "hour": 8, "state": "dialog", "in_dialog": True},
                },
            )
        if request.url.path == "/enqueue":
            enqueued_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"queued": 1})
        return httpx.Response(404)

    driver = XdotoolUiDriver(runner=fake_run, sleep_fn=lambda _s: None)
    rec = SessionRecorder(tmp_path / "sess")
    runner = AutoplaySessionRunner(
        ipc_base_url="http://127.0.0.1:8090",
        ui_driver=driver,
        recorder=rec,
        policy_fn=lambda _st, _vf: AutoQACommand(cmd_id=AutoQACmd.PATROL_CENTER, arg0=12),
        transport=httpx.MockTransport(handler),
    )

    assert runner.bootstrap_to_overworld(slot_index=0, max_attempts=2, wait_between_s=0.0, sleep_fn=lambda _s: None) is True
    step = runner.step_once(frame_rgb=np.full((64, 64, 3), 128, dtype=np.uint8))
    assert step["telemetry_logged"] is True
    assert step["dialog_advanced"] is True
    assert step["visual_findings"] == 0
    assert step["enqueued_command"]["cmd_id"] == int(AutoQACmd.PATROL_CENTER)
    assert len(enqueued_payloads) == 1


def test_cli_autoplay_session_finalize_only(tmp_path: Path, capsys) -> None:
    sess_dir = tmp_path / "cli_sess"
    rc = cli_main(["autoplay-session", "--mod", "Native", "--session-dir", str(sess_dir), "--finalize-only"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mod_name"] == "Native"
    assert out["crash_classification"] == "HEALTHY"
    assert (sess_dir / "session_report.json").is_file()


def test_one_click_up_script_help_and_structure() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    up_script = repo_root / "scripts" / "up.sh"
    assert up_script.is_file()
    res = subprocess.run(["bash", str(up_script), "--help"], capture_output=True, text=True, check=False)
    assert res.returncode == 0
    assert "--mode <gpu-studio|stress|local>" in res.stdout
    assert "--with-gateway" in res.stdout
    assert "--with-autoplay" in res.stdout
    assert "--down" in res.stdout
