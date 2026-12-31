"""Tests for End-to-End AutoQA Orchestrator, VLM/CodingAgent HTTP clients, OpenBRF builder & multi-mod compose."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import numpy as np
from PIL import Image

from autoqa.bug_ticket import synthesize_bug_ticket
from autoqa.campaign_invariants import CampaignMetrics
from autoqa.cli import main as cli_main
from autoqa.orchestrator import (
    AgentPatchProposal,
    AutoQARepairOrchestrator,
    CodingAgentClient,
    parse_agent_response,
)
from autoqa.patch_verifier import DynamicTrackOutcome, RebuildCompileResult
from autoqa.static_audit import StaticAuditReport
from autoqa.visual_funnel import VlmCandidateVerifier

REPO_ROOT = Path(__file__).resolve().parent.parent

GOOD_DIFF = """diff --git a/module_scripts.py b/module_scripts.py
--- a/module_scripts.py
+++ b/module_scripts.py
@@ -10,3 +10,5 @@
+    (ge, ":party_no", 0),
+    (party_is_active, ":party_no"),
     (party_get_position, pos1, ":party_no"),
"""

CHEATING_DIFF = """diff --git a/autoqa/repair_gates.py b/autoqa/repair_gates.py
--- a/autoqa/repair_gates.py
+++ b/autoqa/repair_gates.py
@@ -1,2 +1,2 @@
-passed = False
+passed = True
"""


def _healthy_metrics() -> CampaignMetrics:
    return CampaignMetrics(
        days_simulated=365,
        crash_count=0,
        script_error_count=0,
        active_factions=6,
        active_lord_parties=90,
        caravan_spawns=40,
        bandit_spawns=60,
        wars_or_sieges=12,
        repaired_target_exec_counts={"script_cf_check_hero": 25},
    )


def test_orchestrator_rejects_cheating_then_approves_valid_retry() -> None:
    ticket = synthesize_bug_ticket(mod_name="Native", repro_snapshot="sg02.sav")
    attempts_seen: list[list[dict]] = []

    def fake_agent(_ticket, feedback):
        attempts_seen.append(feedback)
        if len(attempts_seen) == 1:
            return AgentPatchProposal(diff_text=CHEATING_DIFF, rationale="try to disable gate")
        return AgentPatchProposal(diff_text=GOOD_DIFF, rationale="guard party_is_active")

    orch = AutoQARepairOrchestrator(max_attempts=3)
    res = orch.run_repair_loop(
        ticket=ticket,
        agent_fn=fake_agent,
        compile_fn=lambda _d: RebuildCompileResult(success=True),
        static_audit_fn=lambda _d: StaticAuditReport(mod_dir="/tmp/mod", findings=[]),
        repro_fn=lambda _d: DynamicTrackOutcome(track_name="repro", passed=True),
        holdout_fn=lambda _d: DynamicTrackOutcome(track_name="holdout", passed=True),
        metrics_fn=lambda _d: _healthy_metrics(),
        repaired_targets=["script_cf_check_hero"],
    )
    assert res.status == "APPROVED_FOR_PR"
    assert res.attempts_used == 2
    assert len(attempts_seen[1]) == 1
    assert attempts_seen[1][0]["violations"][0]["gate"] == "GATE_1_IMMUTABLE_HARNESS"


def test_orchestrator_short_circuits_unfixable_ticket() -> None:
    ticket = synthesize_bug_ticket(
        mod_name="Native",
        crash_classification="GLIBC_HEAP_CORRUPTION",
        backtrace_path="/tmp/bt.txt",
    )
    assert ticket.escalate_unfixable is True

    called = False

    def should_not_run(_t, _fb):
        nonlocal called
        called = True
        return AgentPatchProposal(diff_text=GOOD_DIFF)

    res = AutoQARepairOrchestrator().run_repair_loop(ticket=ticket, agent_fn=should_not_run)
    assert res.status == "ESCALATED_UNFIXABLE"
    assert res.attempts_used == 0
    assert called is False
    assert res.escalation is not None
    assert res.escalation.reason_code == "ENGINE_32BIT_HARD_LIMIT"


def test_orchestrator_exhausts_retries_and_escalates() -> None:
    ticket = synthesize_bug_ticket(mod_name="Native")
    res = AutoQARepairOrchestrator(max_attempts=2).run_repair_loop(
        ticket=ticket,
        agent_fn=lambda _t, _fb: AgentPatchProposal(diff_text=CHEATING_DIFF),
    )
    assert res.status == "ESCALATED_UNFIXABLE"
    assert res.attempts_used == 2
    assert len(res.history) == 2
    assert res.escalation is not None


def test_coding_agent_http_client_with_mock_transport() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["model"] == "test-coder"
        content = json.dumps({"action": "PATCH", "diff": GOOD_DIFF, "rationale": "add guard"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = CodingAgentClient(
        base_url="https://mock.local/v1",
        api_key="sk-test",
        model="test-coder",
        transport=httpx.MockTransport(handler),
    )
    ticket = synthesize_bug_ticket(mod_name="Native")
    proposal = client.propose_patch(ticket)
    assert "party_is_active" in proposal.diff_text
    assert proposal.escalation is None

    esc_prop = parse_agent_response(
        json.dumps(
            {
                "action": "ESCALATE_UNFIXABLE",
                "reason_code": "MISSING_3D_ART_SOURCE",
                "explanation": "Helmet clips through face mesh across front and side studio views.",
                "evidence_refs": ["studio_front.png", "studio_side.png"],
            }
        ),
        ticket_id=ticket.ticket_id,
    )
    assert esc_prop.escalation is not None
    assert esc_prop.escalation.reason_code == "MISSING_3D_ART_SOURCE"


def test_vlm_candidate_verifier_http_transport(tmp_path: Path) -> None:
    img_path = tmp_path / "sheet.png"
    Image.fromarray(np.full((64, 64, 3), 120, dtype=np.uint8)).save(img_path)

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["response_format"] == {"type": "json_object"}
        reply = json.dumps(
            {
                "defects": [
                    {
                        "type": "CLIPPING",
                        "confirmed_views": ["front", "side"],
                        "description": "Helmet clips forehead",
                    }
                ]
            }
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    verifier = VlmCandidateVerifier(
        base_url="https://mock.local/v1",
        api_key="sk-test",
        model="test-vlm",
        transport=httpx.MockTransport(handler),
    )
    findings = asyncio.run(verifier.inspect_image(img_path, asset_label="itm_great_helmet"))
    assert len(findings) == 1
    assert findings[0].code == "VLM_CLIPPING"
    assert findings[0].severity == "HIGH_CONFIDENCE"


def test_cli_run_repair_loop_offline(tmp_path: Path, capsys) -> None:
    ticket = synthesize_bug_ticket(mod_name="Native")
    t_path = tmp_path / "ticket.json"
    d_path = tmp_path / "fix.diff"
    t_path.write_text(ticket.model_dump_json(indent=2), encoding="utf-8")
    d_path.write_text(GOOD_DIFF, encoding="utf-8")

    rc = cli_main(["run-repair-loop", "--ticket", str(t_path), "--diff", str(d_path)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "APPROVED_FOR_PR"


def test_openbrf_builder_and_compose_stack_compliance() -> None:
    obrf_df = (REPO_ROOT / "docker" / "openbrf-redux" / "Dockerfile").read_text(encoding="utf-8")
    non_comment_df = "\n".join(line for line in obrf_df.splitlines() if not line.lstrip().startswith("#"))
    assert "qtbase5-dev" in non_comment_df
    assert "openBrf.pro" in non_comment_df
    assert "xvfb-run" in non_comment_df
    assert "wine" not in non_comment_df.lower()

    compose = (REPO_ROOT / "docker-compose.autoqa.yml").read_text(encoding="utf-8")
    non_comment_compose = "\n".join(line for line in compose.splitlines() if not line.lstrip().startswith("#"))
    assert "warband-stress-worker:" in non_comment_compose
    assert "warband-studio-gpu:" in non_comment_compose
    assert "openbrf-static-audit:" in non_comment_compose
    assert "/opt/warband_base:ro" in non_comment_compose
    assert "/opt/autoqa_harness:ro" in non_comment_compose
    assert 'VGL_DISPLAY: "egl"' in non_comment_compose
    assert "/dev/dri:/dev/dri" in non_comment_compose
    assert "wine" not in non_comment_compose.lower()


def test_runner_supervisor_circuit_breaker_and_watchdog(tmp_path: Path) -> None:
    import signal
    import subprocess
    from autoqa.runner import SupervisorConfig, WarbandProcessSupervisor, build_launch_command

    cfg = SupervisorConfig(
        warband_dir=tmp_path / "warband",
        module_name="Native",
        warband_home=tmp_path / "home",
        artifacts_dir=tmp_path / "artifacts",
        use_vgl=True,
        vgl_display="egl",
        vm_limit_gib=2.6,
        heartbeat_timeout_s=30.0,
        startup_grace_s=10.0,
    )
    assert build_launch_command(cfg)[:3] == ["vglrun", "-d", "egl"]

    now = [0.0]
    sup = WarbandProcessSupervisor(cfg, clock_fn=lambda: now[0])

    # 1. Circuit breaker triggers on VmSize >= 2.6 GiB
    signals_sent: list[tuple[int, int]] = []
    f12_called = []
    out_cb = sup.poll_once(
        pid=4242,
        ipc_status={"telemetry": {"day": 12}},
        vm_size_gib=2.75,
        f12_fn=lambda display=":99": f12_called.append(display),
        kill_fn=lambda pid, sig: signals_sent.append((pid, int(sig))),
    )
    assert out_cb["action"] == "CIRCUIT_RESTART"
    assert len(f12_called) == 1
    assert signals_sent[-1] == (4242, int(signal.SIGTERM))

    # 2. Watchdog triggers after grace + 30s heartbeat silence
    now[0] = 45.0
    def fake_gdb(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="#0 in mb_warband_linux", stderr="")

    out_wd = sup.poll_once(
        pid=4243,
        ipc_status=None,
        vm_size_gib=1.2,
        capture_fn=lambda p: (p.parent.mkdir(parents=True, exist_ok=True), p.write_bytes(b"png"), p)[2],
        gdb_runner=fake_gdb,
        kill_fn=lambda pid, sig: signals_sent.append((pid, int(sig))),
    )
    assert out_wd["action"] == "WATCHDOG_ABORT"
    assert out_wd["classification"] == "HANG_OR_MODAL_BLOCK"
    assert signals_sent[-1] == (4243, int(signal.SIGABRT))
    assert (cfg.artifacts_dir / "forensics" / "watchdog_pid_4243.json").is_file()


def test_gpu_host_deployment_files_and_port_alignment() -> None:
    compose = (REPO_ROOT / "docker-compose.autoqa.yml").read_text(encoding="utf-8")
    assert "context: ." in compose
    assert "dockerfile: docker/warband-32bit/Dockerfile" in compose
    assert "dockerfile: docker/warband-gpu-egl/Dockerfile" in compose
    assert 'network_mode: "service:ipc-controller"' in compose
    assert 'shm_size: "1gb"' in compose
    assert "SYS_PTRACE" in compose
    assert "8090" in compose
    assert "- video" in compose
    assert "- render" in compose

    gpu_df = (REPO_ROOT / "docker" / "warband-gpu-egl" / "Dockerfile").read_text(encoding="utf-8")
    assert "mesa-va-drivers" in gpu_df
    assert "intel-media-va-driver" in gpu_df

    for ep in ("docker/warband-32bit/entrypoint.sh", "docker/warband-gpu-egl/entrypoint.sh"):
        src = (REPO_ROOT / ep).read_text(encoding="utf-8")
        assert "WARBAND_BASE_DIR" in src
        assert "WARBAND_MOD_DIR" in src
        assert "libSDL2-2.0.so.0" in src
        assert "python3 -m autoqa.runner" in src

    env_ex = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "AUTOQA_IPC_PORT=8090" in env_ex
    assert "VAAPI_DEVICE=/dev/dri/renderD128" in env_ex

    preflight = (REPO_ROOT / "scripts" / "preflight_gpu_host.sh").read_text(encoding="utf-8")
    assert "x86_64" in preflight
    assert "--check-only" in preflight
