"""Offline unit tests for Stage 3 GPU Studio, MIT-SHM capture, CV/OCR/VLM funnel, and Bug Ticket synthesis."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from autoqa.bug_ticket import synthesize_bug_ticket, write_bug_ticket
from autoqa.sourcemap import ResolvedLogEntry
from autoqa.static_audit import AuditFinding
from autoqa.studio_capture import (
    STUDIO_VIEWS,
    MitShmCapturer,
    build_ffmpeg_vaapi_command,
    capture_4view_studio_sequence,
)
from autoqa.visual_funnel import (
    analyze_frame_pixels,
    parse_vlm_defects_response,
    run_hud_ocr_check,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# 1. GPU VirtualGL EGL Docker & entrypoint invariants
# ---------------------------------------------------------------------------
def test_gpu_egl_docker_and_entrypoint_invariants() -> None:
    dockerfile = (REPO_ROOT / "docker" / "warband-gpu-egl" / "Dockerfile").read_text(encoding="utf-8")
    entrypoint = (REPO_ROOT / "docker" / "warband-gpu-egl" / "entrypoint.sh").read_text(encoding="utf-8")

    assert "dpkg --add-architecture i386" in dockerfile
    assert "virtualgl32" in dockerfile
    assert "dpkg -i" not in dockerfile
    assert "apt-get install -y --no-install-recommends /tmp/vgl64.deb /tmp/vgl32.deb" in dockerfile
    assert "VGL_DISPLAY=egl" in dockerfile
    assert "WARBAND_PROFILE=studio_visual" in dockerfile
    assert "tesseract-ocr" in dockerfile

    assert "libvglfaker.so" in entrypoint
    assert "vglrun -d" in entrypoint
    assert "exec vglrun" not in entrypoint
    assert 'vglrun -d "${VGL_DISPLAY}" ./mb_warband_linux &' in entrypoint
    assert "h264_vaapi" in entrypoint
    assert "libSDL2-2.0.so.0" in entrypoint
    assert "libGLEW.so.1.10" in entrypoint and "libGLEW.so.2.1" in entrypoint
    assert entrypoint.count("-movflags +frag_keyframe+empty_moov") == 2
    assert "APP_PID=$!" in entrypoint
    assert "trap forward_sig INT TERM" in entrypoint
    assert "trap cleanup EXIT" in entrypoint
    assert 'kill -INT "${FFMPEG_PID}"' in entrypoint
    assert 'wait "${FFMPEG_PID}"' in entrypoint
    assert 'kill -TERM "${XVFB_PID}"' in entrypoint
    assert 'wait "${XVFB_PID}"' in entrypoint
    assert 'exit "${RC}"' in entrypoint


# ---------------------------------------------------------------------------
# 2. MIT-SHM capture & 4-view studio contact sheet
# ---------------------------------------------------------------------------
def test_4view_studio_capture_and_ffmpeg_vaapi_cmd(tmp_path: Path) -> None:
    view_colors = [
        (180, 180, 180),
        (160, 190, 160),
        (160, 160, 190),
        (190, 170, 150),
    ]
    current_view = [0]
    triggered: list[int] = []

    def trigger_view(idx: int) -> None:
        triggered.append(idx)
        current_view[0] = idx

    def fake_grab(reg):
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        frame[:, :] = view_colors[current_view[0]]
        return frame

    capturer = MitShmCapturer(display=":99", grab_fn=fake_grab)
    views, sheet_path = capture_4view_studio_sequence(
        capturer=capturer,
        trigger_view_fn=trigger_view,
        out_dir=tmp_path / "studio",
        asset_id="itm_great_helmet",
    )

    assert triggered == [0, 1, 2, 3]
    assert tuple(views.keys()) == STUDIO_VIEWS
    assert sheet_path.is_file()
    img = Image.open(sheet_path)
    assert img.size == (1280, 720)

    ff_cmd = build_ffmpeg_vaapi_command(":99", tmp_path / "out.mp4")
    assert "-vaapi_device" in ff_cmd and "h264_vaapi" in ff_cmd


# ---------------------------------------------------------------------------
# 3. Stage 1 CV zero-token pixel filter
# ---------------------------------------------------------------------------
def test_stage1_pixel_filter_detects_hard_rendering_defects() -> None:
    # Black screen
    black = np.zeros((180, 320, 3), dtype=np.uint8)
    codes_black = {f.code for f in analyze_frame_pixels(black)}
    assert "BLACK_SCREEN" in codes_black

    # Pure-black foreground silhouette on bright studio backdrop
    studio = np.full((180, 320, 3), 180, dtype=np.uint8)
    studio[40:145, 90:230, :] = 2
    codes_sil = {f.code for f in analyze_frame_pixels(studio, studio_mode=True)}
    assert "BLACK_SILHOUETTE" in codes_sil

    # Green sky + white ground anomaly
    env = np.full((180, 320, 3), 110, dtype=np.uint8)
    env[:45, :, :] = (20, 230, 20)
    env[135:, :, :] = (255, 255, 255)
    codes_env = {f.code for f in analyze_frame_pixels(env)}
    assert "ABNORMAL_SKY_GROUND" in codes_env

    # Yellow font mosaic block + freeze check
    menu = np.full((180, 320, 3), 60, dtype=np.uint8)
    menu[30:110, 40:260, :] = (240, 220, 10)
    codes_menu = {f.code for f in analyze_frame_pixels(menu, prev_rgb=menu.copy())}
    assert "FONT_YELLOW_BLOCK" in codes_menu
    assert "FRAME_FREEZE" in codes_menu


# ---------------------------------------------------------------------------
# 4. Stage 2 HUD OCR & Stage 3 VLM >= 2-view consensus gate
# ---------------------------------------------------------------------------
def test_stage2_ocr_and_stage3_vlm_multiview_consensus() -> None:
    frame = np.full((180, 320, 3), 40, dtype=np.uint8)
    # Paint red error text pixels in bottom-left ROI
    frame[120:150, 20:120, :] = (220, 20, 20)

    def fake_ocr(roi: np.ndarray) -> str:
        # 2D mask is the red-text ROI; 3D array is the blank menu ROI
        if roi.ndim == 2:
            return "SCRIPT ERROR ON OPCODE 522; UNABLE TO OPEN FILE Textures/x.dds"
        return ""

    ocr_findings = run_hud_ocr_check(frame, expect_menu_text=True, ocr_fn=fake_ocr)
    ocr_codes = {f.code for f in ocr_findings}
    assert {"OCR_SCRIPT_ERROR", "OCR_MISSING_FILE", "OCR_BLANK_MENU"} <= ocr_codes

    # VLM consensus: >= 2 views -> HIGH_CONFIDENCE; 1 view -> CANDIDATE_LOW_CONFIDENCE
    vlm_raw = """```json
    {
      "defects": [
        {"type": "CLIPPING", "confirmed_views": ["front", "side"], "description": "Helmet clips through face"},
        {"type": "UV_STRETCH", "confirmed_views": ["back"], "description": "Minor cape stretch"}
      ]
    }
    ```"""
    vlm_findings = parse_vlm_defects_response(vlm_raw)
    assert len(vlm_findings) == 2
    assert vlm_findings[0].code == "VLM_CLIPPING" and vlm_findings[0].severity == "HIGH_CONFIDENCE"
    assert vlm_findings[1].code == "VLM_UV_STRETCH" and vlm_findings[1].severity == "CANDIDATE_LOW_CONFIDENCE"


# ---------------------------------------------------------------------------
# 5. Two-stage structured JSON Bug Ticket synthesis
# ---------------------------------------------------------------------------
def test_two_stage_bug_ticket_synthesis_and_escalation(tmp_path: Path) -> None:
    log_entry = ResolvedLogEntry(
        kind="script_error",
        message="SCRIPT ERROR: Invalid Faction ID",
        opcode_id=522,
        opcode_name="faction_get_slot",
        block_type="script",
        block_key="shield_item_set_banner",
        stmt_idx=1,
        file_path="module_scripts.py",
        start_line=42,
        end_line=42,
        snippet="(faction_get_slot, ':banner', ':fac', 10)",
    )
    static_err = AuditFinding(
        code="TEXTURE_CASE_MISMATCH",
        severity="ERROR",
        path="Textures/Tunic1.dds",
        message="Case mismatch",
    )

    ticket = synthesize_bug_ticket(
        mod_name="MyMod",
        log_entries=[log_entry],
        static_findings=[static_err],
        repro_snapshot="archive/milestones/day_030.sav",
        llm_refiner=lambda raw: {"title": "Refined: Invalid faction slot read in shield_item_set_banner"},
    )
    assert ticket.severity == "P1_HIGH"
    assert ticket.category == "SCRIPT_ERROR"
    assert ticket.title.startswith("Refined:")
    assert ticket.escalate_unfixable is False
    assert "module_scripts.py" in ticket.suggested_fix_scope

    out_path = write_bug_ticket(ticket, tmp_path / "ticket.json")
    loaded = json.loads(out_path.read_text(encoding="utf-8"))
    assert loaded["ticket_id"] == ticket.ticket_id

    # Pure 3D clipping visual defect without code/static cause -> ESCALATE_UNFIXABLE
    vlm_clip = parse_vlm_defects_response(
        '{"defects":[{"type":"CLIPPING","confirmed_views":["front","closeup"],"description":"Face pokes helmet"}]}'
    )
    art_ticket = synthesize_bug_ticket(mod_name="MyMod", visual_findings=vlm_clip)
    assert art_ticket.escalate_unfixable is True
    assert "3D art" in art_ticket.escalate_reason


# ---------------------------------------------------------------------------
# 6. P1 Regression Tests (VLM dedup/malformed JSON, desert tone, capture sync, Stage B refiner)
# ---------------------------------------------------------------------------
def test_vlm_confirmed_views_dedup_and_malformed_json_resilience() -> None:
    # Duplicate view ["front", "front"] must downgrade to CANDIDATE_LOW_CONFIDENCE
    dup_raw = '{"defects":[{"type":"CLIPPING","confirmed_views":["front","front"],"description":"Dup view"}]}'
    dup_findings = parse_vlm_defects_response(dup_raw)
    assert len(dup_findings) == 1
    assert dup_findings[0].severity == "CANDIDATE_LOW_CONFIDENCE"
    assert dup_findings[0].metrics["view_count"] == 1
    assert dup_findings[0].metrics["confirmed_views"] == ["front"]

    # <think>...</think> preamble + mixed-case valid views still parses cleanly
    think_raw = (
        '<think>Checking front and side...</think>\n'
        'Result: {"defects":[{"type":"NORMAL_FLIP","confirmed_views":["FRONT"," Side ","invalid_view"],"description":"Inverted normal"}]} trailing'
    )
    think_findings = parse_vlm_defects_response(think_raw)
    assert len(think_findings) == 1
    assert think_findings[0].code == "VLM_NORMAL_FLIP"
    assert think_findings[0].severity == "HIGH_CONFIDENCE"
    assert think_findings[0].metrics["view_count"] == 2
    assert think_findings[0].metrics["confirmed_views"] == ["front", "side"]

    # Completely malformed VLM output must not raise; returns degraded low-confidence warning
    bad_findings = parse_vlm_defects_response("<think>oops</think> not valid json at all {{{")
    assert len(bad_findings) == 1
    assert bad_findings[0].code == "VLM_PARSE_ERROR"
    assert bad_findings[0].severity == "CANDIDATE_LOW_CONFIDENCE"


def test_stage1_yellow_block_excludes_desert_warm_tones() -> None:
    # Desert / wheat field warm palette (low saturation) must NOT trigger FONT_YELLOW_BLOCK
    desert = np.full((180, 320, 3), (210, 185, 110), dtype=np.uint8)
    desert_codes = {f.code for f in analyze_frame_pixels(desert)}
    assert "FONT_YELLOW_BLOCK" not in desert_codes

    # Bright saturated yellow mosaic block MUST trigger HIGH_CONFIDENCE FONT_YELLOW_BLOCK
    corrupted = np.full((180, 320, 3), 50, dtype=np.uint8)
    corrupted[20:120, 40:260, :] = (240, 220, 10)
    corrupted_findings = [f for f in analyze_frame_pixels(corrupted) if f.code == "FONT_YELLOW_BLOCK"]
    assert len(corrupted_findings) == 1
    assert corrupted_findings[0].severity == "HIGH_CONFIDENCE"


def test_4view_studio_capture_sync_order(tmp_path: Path, monkeypatch) -> None:
    events: list[str] = []

    def trigger_view(idx: int) -> None:
        events.append(f"trigger:{idx}")

    def wait_ready(idx: int) -> None:
        events.append(f"wait:{idx}")

    def fake_sleep(sec: float) -> None:
        events.append(f"sleep:{sec}")

    def fake_grab(reg):
        events.append("grab")
        return np.full((60, 80, 3), 128, dtype=np.uint8)

    monkeypatch.setattr("autoqa.studio_capture.time.sleep", fake_sleep)
    capturer = MitShmCapturer(display=":99", grab_fn=fake_grab)
    capture_4view_studio_sequence(
        capturer=capturer,
        trigger_view_fn=trigger_view,
        out_dir=tmp_path / "sync_studio",
        asset_id="itm_sync_test",
        wait_ready_fn=wait_ready,
        settle_seconds=0.05,
    )

    expected: list[str] = []
    for idx in range(4):
        expected.extend([f"trigger:{idx}", f"wait:{idx}", "sleep:0.05", "grab"])
    assert events == expected


def test_bug_ticket_stage_b_ignores_non_string_or_blank_refiner_fields() -> None:
    static_err = AuditFinding(
        code="TEXTURE_MISSING",
        severity="ERROR",
        path="Textures/missing.dds",
        message="Missing texture",
    )

    ticket = synthesize_bug_ticket(
        mod_name="MyMod",
        static_findings=[static_err],
        llm_refiner=lambda raw: {  # type: ignore[arg-type,return-value]
            "title": 12345,
            "root_cause_hypothesis": "   ",
        },
    )
    assert ticket.title == "[MyMod] Static pre-flight error TEXTURE_MISSING on Textures/missing.dds"
    assert ticket.root_cause_hypothesis == "Missing texture"
