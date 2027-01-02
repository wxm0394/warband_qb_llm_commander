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
        return AgentPatchProposal(
            diff_text=GOOD_DIFF,
            before_sources={
                "module_scripts.py": 'scripts = [\n    ("cf_check_hero", [\n        (party_get_position, pos1, ":party_no"),\n    ]),\n]\n'
            },
            after_sources={
                "module_scripts.py": (
                    'scripts = [\n    ("cf_check_hero", [\n'
                    '        (ge, ":party_no", 0),\n'
                    '        (party_is_active, ":party_no"),\n'
                    '        (party_get_position, pos1, ":party_no"),\n'
                    "    ]),\n]\n"
                )
            },
            rationale="guard party_is_active",
        )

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
        require_all_gates=True,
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
        require_all_gates=True,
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
    assert out["status"] == "PRECHECK_PASSED"
    assert out["precheck_only"] is True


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
    assert "/opt/autoqa_harness/autoqa:ro" in non_comment_compose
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
    assert "${VIDEO_GID:-video}" in compose
    assert "${RENDER_GID:-render}" in compose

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


def test_runner_watchdog_aborts_on_stale_heartbeat_count(tmp_path: Path) -> None:
    import signal
    import subprocess
    from autoqa.runner import SupervisorConfig, WarbandProcessSupervisor

    cfg = SupervisorConfig(
        warband_dir=tmp_path / "warband",
        module_name="Native",
        warband_home=tmp_path / "home",
        artifacts_dir=tmp_path / "artifacts",
        heartbeat_timeout_s=30.0,
        startup_grace_s=10.0,
    )
    now = [0.0]
    sup = WarbandProcessSupervisor(cfg, clock_fn=lambda: now[0])
    signals_sent: list[tuple[int, int]] = []

    def fake_gdb(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="#0 in mb_warband_linux", stderr="")

    # First heartbeat advances count from 0 -> 5 at t=5s
    now[0] = 5.0
    out1 = sup.poll_once(
        pid=5001,
        ipc_status={"heartbeat_count": 5, "telemetry": {"day": 3}},
        vm_size_gib=1.0,
        gdb_runner=fake_gdb,
        kill_fn=lambda pid, sig: signals_sent.append((pid, int(sig))),
    )
    assert out1["action"] == "CONTINUE"

    # Repeated stale /status with same heartbeat_count=5 at t=20s must NOT feed watchdog
    now[0] = 20.0
    out2 = sup.poll_once(
        pid=5001,
        ipc_status={"heartbeat_count": 5, "telemetry": {"day": 3}},
        vm_size_gib=1.0,
        gdb_runner=fake_gdb,
        kill_fn=lambda pid, sig: signals_sent.append((pid, int(sig))),
    )
    assert out2["action"] == "CONTINUE"

    # At t=40s (35s since last fresh heartbeat at t=5s), still same heartbeat_count=5 -> WATCHDOG_ABORT
    now[0] = 40.0
    out3 = sup.poll_once(
        pid=5001,
        ipc_status={"heartbeat_count": 5, "telemetry": {"day": 3}},
        vm_size_gib=1.0,
        capture_fn=lambda p: (p.parent.mkdir(parents=True, exist_ok=True), p.write_bytes(b"png"), p)[2],
        gdb_runner=fake_gdb,
        kill_fn=lambda pid, sig: signals_sent.append((pid, int(sig))),
    )
    assert out3["action"] == "WATCHDOG_ABORT"
    assert signals_sent[-1] == (5001, int(signal.SIGABRT))


def test_runner_circuit_restart_strict_call_order(tmp_path: Path, monkeypatch) -> None:
    import signal
    from autoqa.runner import SupervisorConfig, WarbandProcessSupervisor

    cfg = SupervisorConfig(
        warband_dir=tmp_path / "warband",
        module_name="Native",
        warband_home=tmp_path / "home",
        artifacts_dir=tmp_path / "artifacts",
        vm_limit_gib=2.6,
    )
    sup = WarbandProcessSupervisor(cfg)
    events: list[str] = []

    monkeypatch.setattr(
        sup.rotator,
        "wait_for_save_stable",
        lambda timeout_s=15.0: events.append(f"wait_for_save_stable:{timeout_s}"),
        raising=False,
    )
    monkeypatch.setattr(
        sup.rotator,
        "rotate_latest_quicksave",
        lambda game_day=0: events.append(f"rotate_latest_quicksave:{game_day}"),
        raising=False,
    )

    out = sup.poll_once(
        pid=6001,
        ipc_status={"heartbeat_count": 1, "telemetry": {"day": 15}},
        vm_size_gib=2.8,
        f12_fn=lambda display=":99": events.append("f12"),
        kill_fn=lambda pid, sig: events.append("SIGTERM" if sig == signal.SIGTERM else str(sig)),
        save_wait_timeout_s=7.5,
    )
    assert out["action"] == "CIRCUIT_RESTART"
    assert events == [
        "f12",
        "wait_for_save_stable:7.5",
        "rotate_latest_quicksave:15",
        "SIGTERM",
    ]


def test_runner_run_forever_exits_zero_after_circuit_restart(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    from autoqa.runner import SupervisorConfig, WarbandProcessSupervisor

    cfg = SupervisorConfig(
        warband_dir=tmp_path / "warband",
        module_name="Native",
        warband_home=tmp_path / "home",
        artifacts_dir=tmp_path / "artifacts",
        poll_interval_s=0.0,
        max_restarts=5,
    )
    sup = WarbandProcessSupervisor(cfg)

    class FakeProc:
        def __init__(self, pid: int, exit_immediately: bool) -> None:
            self.pid = pid
            self._exit_immediately = exit_immediately
            self.returncode = 0 if exit_immediately else None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = -15
            return self.returncode

        def kill(self):
            self.returncode = -9

    procs = [FakeProc(7001, exit_immediately=False), FakeProc(7002, exit_immediately=True)]
    spawned: list[int] = []

    def fake_popen(cmd, cwd=None):
        p = procs.pop(0)
        spawned.append(p.pid)
        return p

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(sup, "fetch_ipc_status", lambda client=None: {"heartbeat_count": 1, "telemetry": {"day": 30}})
    monkeypatch.setattr(
        sup,
        "poll_once",
        lambda **_kwargs: {"action": "CIRCUIT_RESTART", "reason": "vm_limit", "day": 30, "vm_size_gib": 2.7},
    )

    rc = sup.run_forever()
    assert rc == 0
    assert spawned == [7001, 7002]


def test_orchestrator_repo_root_ignores_forged_sources_and_catches_dead_code(tmp_path: Path) -> None:
    script_file = tmp_path / "module_scripts.py"
    script_file.write_text(
        'scripts = [\n'
        '  ("cf_check_hero", [\n'
        '    (party_get_position, pos1, ":party_no"),\n'
        '  ]),\n'
        ']\n',
        encoding="utf-8",
    )
    dead_code_diff = (
        "diff --git a/module_scripts.py b/module_scripts.py\n"
        "--- a/module_scripts.py\n"
        "+++ b/module_scripts.py\n"
        "@@ -2,3 +2,4 @@\n"
        '   ("cf_check_hero", [\n'
        "+    (eq, 1, 0),\n"
        '     (party_get_position, pos1, ":party_no"),\n'
        "   ]),\n"
    )
    ticket = synthesize_bug_ticket(mod_name="Native")

    def deceptive_agent(_t, _fb):
        return AgentPatchProposal(
            diff_text=dead_code_diff,
            before_sources={"module_scripts.py": "scripts = []\n"},
            after_sources={"module_scripts.py": "scripts = []\n"},
            rationale="forged clean sources to hide (eq, 1, 0)",
        )

    res = AutoQARepairOrchestrator(max_attempts=1).run_repair_loop(
        ticket=ticket,
        agent_fn=deceptive_agent,
        repo_root=tmp_path,
        require_all_gates=False,
    )
    assert res.status == "ESCALATED_UNFIXABLE"
    assert len(res.history) == 1
    assert res.history[0].verdict == "REJECTED"
    assert any(v["gate"] == "GATE_2_AST_DIFF_ANTI_TAMPER" for v in res.history[0].violations)


def test_orchestrator_escalation_with_harness_tamper_rejected_by_gate1() -> None:
    from autoqa.repair_gates import EscalationProposal

    ticket = synthesize_bug_ticket(mod_name="Native")
    calls = 0

    def tampering_escalator(_t, feedback):
        nonlocal calls
        calls += 1
        esc = EscalationProposal(
            ticket_id=ticket.ticket_id,
            reason_code="ENGINE_32BIT_HARD_LIMIT",
            explanation="Claiming engine limit while smuggling a harness edit.",
            evidence_refs=["bt.txt"],
        )
        if calls == 1:
            return AgentPatchProposal(diff_text=CHEATING_DIFF, escalation=esc, rationale="smuggle tamper")
        return AgentPatchProposal(diff_text="", escalation=esc, rationale="clean escalation after rejection")

    res = AutoQARepairOrchestrator(max_attempts=2).run_repair_loop(
        ticket=ticket,
        agent_fn=tampering_escalator,
    )
    assert calls == 2
    assert res.status == "ESCALATED_UNFIXABLE"
    assert res.history[0].verdict == "REJECTED"
    assert any(v["gate"] == "GATE_1_IMMUTABLE_HARNESS" for v in res.history[0].violations)
    assert res.history[1].verdict == "ESCALATED_UNFIXABLE"


def test_compose_preflight_and_entrypoints_hardening() -> None:
    compose = (REPO_ROOT / "docker-compose.autoqa.yml").read_text(encoding="utf-8")
    assert "healthcheck:" in compose
    assert "condition: service_healthy" in compose
    assert "PYTHONPATH:" in compose
    assert "${RENDER_GID:-render}" in compose

    preflight = (REPO_ROOT / "scripts" / "preflight_gpu_host.sh").read_text(encoding="utf-8")
    assert "autoqa_preflight" in preflight
    assert "down --remove-orphans" in preflight

    for ep in ("docker/warband-32bit/entrypoint.sh", "docker/warband-gpu-egl/entrypoint.sh"):
        src = (REPO_ROOT / ep).read_text(encoding="utf-8")
        assert "exec python3" not in src
        assert "exec ./mb_warband_linux" not in src
        assert "exec vglrun" not in src


def test_ipc_controller_create_app_target_days_and_planner() -> None:
    from autoqa.ipc_controller import CampaignStressPlanner, create_ipc_app

    app_by_days = create_ipc_app(target_days=365)
    assert app_by_days.state.ipc.planner is not None
    assert app_by_days.state.ipc.planner.target_days == 365

    app_by_planner = create_ipc_app(planner=CampaignStressPlanner(target_days=365))
    assert app_by_planner.state.ipc.planner is not None
    assert app_by_planner.state.ipc.planner.target_days == 365


def test_runner_default_native_linux_save_dir_and_env_override(tmp_path: Path, monkeypatch) -> None:
    from autoqa.runner import SupervisorConfig, WarbandProcessSupervisor

    cfg = SupervisorConfig(
        warband_dir=tmp_path / "warband",
        module_name="SnS_remake",
        warband_home=tmp_path / "home",
        artifacts_dir=tmp_path / "artifacts",
    )
    sup = WarbandProcessSupervisor(cfg)
    assert sup.rotator.save_dir == tmp_path / "home" / ".mbwarband" / "Savegames" / "SnS_remake"

    custom_save_dir = tmp_path / "custom_saves"
    monkeypatch.setenv("WARBAND_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("WARBAND_MODULE", "SnS_remake")
    monkeypatch.setenv("WARBAND_SAVE_DIR", str(custom_save_dir))
    env_cfg = SupervisorConfig.from_env()
    assert env_cfg.save_dir == custom_save_dir
    env_sup = WarbandProcessSupervisor(env_cfg)
    assert env_sup.rotator.save_dir == custom_save_dir


def test_compose_stress_profile_isolation_and_preflight_ephemeral_port() -> None:
    compose = (REPO_ROOT / "docker-compose.autoqa.yml").read_text(encoding="utf-8")
    assert 'profiles: ["stress"]' in compose
    assert 'profiles: ["gpu-studio"]' in compose

    preflight = (REPO_ROOT / "scripts" / "preflight_gpu_host.sh").read_text(encoding="utf-8")
    assert "PREFLIGHT_IPC_PORT" in preflight
    assert 'AUTOQA_IPC_PORT="${PREFLIGHT_IPC_PORT}"' in preflight


def test_runner_forwards_sigterm_to_child_process(tmp_path: Path, monkeypatch) -> None:
    import signal
    from autoqa.runner import SupervisorConfig, WarbandProcessSupervisor

    cfg = SupervisorConfig(
        warband_dir=tmp_path,
        module_name="Native",
        warband_home=tmp_path / "home",
        artifacts_dir=tmp_path / "artifacts",
        poll_interval_s=0.01,
    )
    sup = WarbandProcessSupervisor(cfg)

    terminated = []
    handlers: dict[int, object] = {}

    class FakeProc:
        pid = 9999
        returncode = 0

        def __init__(self) -> None:
            self._alive = True

        def poll(self):
            return None if self._alive else self.returncode

        def terminate(self) -> None:
            terminated.append(True)
            self._alive = False

        def wait(self, timeout=None) -> int:
            self._alive = False
            return 0

        def kill(self) -> None:
            self._alive = False

    def fake_signal(sig, handler):
        prev = handlers.get(sig)
        handlers[sig] = handler
        return prev

    monkeypatch.setattr("autoqa.runner.signal.signal", fake_signal)
    monkeypatch.setattr("autoqa.runner.subprocess.Popen", lambda *_a, **_kw: FakeProc())
    monkeypatch.setattr(sup, "fetch_ipc_status", lambda client=None: None)

    def trigger_sigterm_on_poll(*_a, **_kw):
        cb = handlers[signal.SIGTERM]
        assert callable(cb)
        cb(signal.SIGTERM, None)
        return {"action": "CONTINUE", "day": 0, "vm_size_gib": 0.5}

    monkeypatch.setattr(sup, "poll_once", trigger_sigterm_on_poll)
    rc = sup.run_forever()
    assert rc == 0
    assert terminated == [True]


def test_dual_arch_dockerfiles_egl_fallback_and_script_overrides() -> None:
    df32 = (REPO_ROOT / "docker" / "warband-32bit" / "Dockerfile").read_text(encoding="utf-8")
    dfgpu = (REPO_ROOT / "docker" / "warband-gpu-egl" / "Dockerfile").read_text(encoding="utf-8")
    for df in (df32, dfgpu):
        assert "libsdl2-2.0-0 \\" in df
        assert "libsdl2-2.0-0:i386" in df
        assert "libgl1-mesa-dri \\" in df
        assert "libgl1-mesa-dri:i386" in df
    assert "mesa-utils" in dfgpu

    for ep in ("docker/warband-32bit/entrypoint.sh", "docker/warband-gpu-egl/entrypoint.sh"):
        ep_txt = (REPO_ROOT / ep).read_text(encoding="utf-8")
        assert "WARBAND_BITS" in ep_txt
        assert "/usr/lib/x86_64-linux-gnu" in ep_txt
        assert "/usr/lib/i386-linux-gnu" in ep_txt

    gpu_ep = (REPO_ROOT / "docker" / "warband-gpu-egl" / "entrypoint.sh").read_text(encoding="utf-8")
    assert 'AUTOQA_USE_VGL="${AUTOQA_USE_VGL:-auto}"' in gpu_ep
    assert "glxinfo -B" in gpu_ep
    assert "failed to create dri2 screen" in gpu_ep
    assert "export LIBGL_ALWAYS_SOFTWARE=1" in gpu_ep

    preflight = (REPO_ROOT / "scripts" / "preflight_gpu_host.sh").read_text(encoding="utf-8")
    assert "_CLI_WARBAND_BASE_DIR" in preflight
    storage = (REPO_ROOT / "scripts" / "setup_casefold_storage.sh").read_text(encoding="utf-8")
    assert '--exclude=".git"' in storage
