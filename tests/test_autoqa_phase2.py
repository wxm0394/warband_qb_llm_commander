"""Offline unit tests for Stage 2 Pure Native Linux Warband AutoQA components."""

from __future__ import annotations

import importlib.util
import signal
import subprocess
import sys
import types
from pathlib import Path

from fastapi.testclient import TestClient

from autoqa.ipc_controller import (
    AUTOQA_MAGIC_HEADER,
    AutoQACmd,
    AutoQACommand,
    CampaignStressPlanner,
    create_ipc_app,
    decode_ipc_command,
)
from autoqa.memory_guard import MemoryCircuitBreaker, parse_vmsize_kb, read_process_vmsize_gib
from autoqa.save_rotator import SavegameRotator
from autoqa.watchdog import (
    HeartbeatWatchdog,
    build_gdb_attach_command,
    build_gdb_core_command,
    build_gdb_run_command,
    classify_crash_backtrace,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
HARNESS_PATH = REPO_ROOT / "module_system" / "plugin_autotest_harness.py"
STORAGE_SCRIPT = REPO_ROOT / "scripts" / "setup_casefold_storage.sh"


class _Sym:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Sym) and self.name == other.name

    def __hash__(self) -> int:
        return hash(self.name)


def _load_autotest_plugin():
    registered: list[str] = []
    compiler_mod = types.ModuleType("compiler")
    compiler_mod.register_plugin = lambda name: registered.append(name)  # type: ignore[attr-defined]

    symbols = [
        "store_script_param",
        "store_current_day",
        "store_time_of_day",
        "party_get_position",
        "set_fixed_point_multiplier",
        "position_get_x",
        "position_get_y",
        "val_div",
        "val_add",
        "val_max",
        "store_troop_gold",
        "store_troop_health",
        "assign",
        "try_for_parties",
        "party_is_active",
        "try_end",
        "try_begin",
        "else_try",
        "eq",
        "ge",
        "gt",
        "str_store_string",
        "send_message_to_url",
        "rest_for_hours",
        "party_relocate_near_party",
        "set_visitor",
        "jump_to_scene",
        "change_screen_mission",
        "start_map_conversation",
        "call_script",
        "finish_mission",
        "mission_cam_set_mode",
        "mission_cam_set_position",
        "init_position",
        "position_set_x",
        "position_set_y",
        "position_set_z",
        "position_rotate_z",
        "set_jump_mission",
        "mtef_visitor_source",
        "aif_start_alarmed",
        "ti_before_mission_start",
    ]
    for sym in symbols:
        setattr(compiler_mod, sym, _Sym(sym))
    for i in range(128):
        setattr(compiler_mod, f"reg{i}", _Sym(f"reg{i}"))
        setattr(compiler_mod, f"s{i}", _Sym(f"s{i}"))
        setattr(compiler_mod, f"pos{i}", _Sym(f"pos{i}"))

    prev = sys.modules.get("compiler")
    sys.modules["compiler"] = compiler_mod
    try:
        spec = importlib.util.spec_from_file_location("plugin_autotest_harness", HARNESS_PATH)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, registered, compiler_mod
    finally:
        if prev is None:
            sys.modules.pop("compiler", None)
        else:
            sys.modules["compiler"] = prev


# ---------------------------------------------------------------------------
# 1. Case-insensitive storage script (ZFS / ext4-loopback / overlay2 redline)
# ---------------------------------------------------------------------------
def test_storage_script_dry_run_and_overlay2_redline() -> None:
    res_zfs = subprocess.run(
        ["bash", str(STORAGE_SCRIPT), "--mode", "zfs", "--dataset", "tank/wb", "--worker-id", "w02", "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "casesensitivity=insensitive" in res_zfs.stdout
    assert "zfs clone tank/wb@base tank/wb-w02" in res_zfs.stdout

    res_ext4 = subprocess.run(
        [
            "bash",
            str(STORAGE_SCRIPT),
            "--mode",
            "ext4-loopback",
            "--image",
            "/srv/wb/mod.img",
            "--mount-dir",
            "/srv/wb/mnt",
            "--mod-name",
            "MyMod",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "mkfs.ext4 -F -O casefold" in res_ext4.stdout
    assert "chattr +F /srv/wb/mnt/MyMod" in res_ext4.stdout

    # Must refuse /var/lib/docker to protect overlay2
    res_blocked = subprocess.run(
        [
            "bash",
            str(STORAGE_SCRIPT),
            "--mode",
            "ext4-loopback",
            "--image",
            "/var/lib/docker/mod.img",
            "--mount-dir",
            "/var/lib/docker/mnt",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_blocked.returncode == 3
    assert "overlay2" in res_blocked.stderr


# ---------------------------------------------------------------------------
# 2. W.R.E.C.K. 365-day autotest harness plugin
# ---------------------------------------------------------------------------
def test_autotest_harness_plugin_injection_and_register_protection() -> None:
    plugin, registered, compiler = _load_autotest_plugin()
    assert registered == ["plugin_autotest_harness"]
    assert [n for n, _ in plugin.scripts] == [
        "autoqa_send_heartbeat",
        "autoqa_pull_next_command",
        "autoqa_set_studio_camera",
        "autoqa_execute_command",
    ]

    orig_body = [(compiler.assign, "$g_existing_url_handler", 1)]
    glob = {
        "scripts": [("game_receive_url_response", orig_body)],
        "mission_templates": [
            ("lead_charge", 0, -1, "Battle", [], []),
            plugin.mission_templates[0],  # mt_autotest_studio must not get timeout injected
        ],
    }
    plugin.preprocess_entities(glob)

    _, url_body = glob["scripts"][0]
    exec_idx = url_body.index((compiler.call_script, "script_autoqa_execute_command"))
    assert (compiler.eq, compiler.reg0, plugin.AUTOQA_MAGIC_HEADER) in url_body[:exec_idx]
    for i in range(6):
        assert (compiler.assign, getattr(compiler, f"reg{96 + i}"), getattr(compiler, f"reg{i}")) in url_body[:exec_idx]
    else_idx = url_body.index(compiler.else_try)
    assert orig_body[0] in url_body[else_idx:]

    # lead_charge received 2 watchdog triggers; mt_autotest_studio kept its 1 original trigger
    assert len(glob["mission_templates"][0][5]) == 2
    assert len(glob["mission_templates"][1][5]) == 2


# ---------------------------------------------------------------------------
# 3. Local HTTP IPC controller & 365-day planner
# ---------------------------------------------------------------------------
def test_ipc_controller_queue_drain_and_365_day_planner() -> None:
    now = [100.0]
    planner = CampaignStressPlanner(
        patrol_interval_days=7,
        quicksave_interval_days=30,
        patrol_party_ids=[10, 11],
        milestone_scene_id=55,
        milestone_enemy_troop_id=77,
    )
    app = create_ipc_app(planner=planner, clock=lambda: now[0])
    client = TestClient(app)

    # Day 1 triggers milestone battle
    r1 = client.get("/heartbeat?day=1&hour=6&state=1&x=10&y=-5&parties=120&hp=100&gold=500")
    assert r1.status_code == 200
    assert int(r1.headers["content-length"]) == len(r1.text)
    cmd1, has_more1 = decode_ipc_command(r1.text)
    assert cmd1.cmd_id == AutoQACmd.START_BATTLE
    assert cmd1.arg0 == 55 and cmd1.arg1 == 77
    assert has_more1 is False

    # Day 7 triggers 2-command batch: PATROL_CENTER (has_more=1) -> /pull -> REST_HOURS (has_more=0)
    r7 = client.get("/heartbeat?day=7&hour=8&state=1")
    cmd7, has_more7 = decode_ipc_command(r7.text)
    assert cmd7.cmd_id == AutoQACmd.PATROL_CENTER and cmd7.arg0 == 10
    assert has_more7 is True

    r_pull = client.get("/pull")
    cmd_rest, has_more_rest = decode_ipc_command(r_pull.text)
    assert cmd_rest.cmd_id == AutoQACmd.REST_HOURS and cmd_rest.arg0 == 24 and cmd_rest.arg2 == 0
    assert has_more_rest is False

    # Day 30 triggers PREPARE_QUICKSAVE
    r30 = client.get("/heartbeat?day=30&hour=12&state=1")
    cmd30, _ = decode_ipc_command(r30.text)
    assert cmd30.cmd_id == AutoQACmd.PREPARE_QUICKSAVE

    # Manual enqueue verifies MAGIC_HEADER and HAS_MORE_FLAG
    enq = client.post(
        "/enqueue",
        json={"commands": [{"cmd_id": int(AutoQACmd.FINISH_MISSION)}, {"cmd_id": int(AutoQACmd.NOOP)}]},
    )
    assert enq.status_code == 200 and enq.json()["queue_depth"] == 2
    p1 = client.get("/pull")
    assert p1.text.startswith(f"{AUTOQA_MAGIC_HEADER}|60|1|")


# ---------------------------------------------------------------------------
# 4. 32-bit VmSize circuit breaker
# ---------------------------------------------------------------------------
def test_memory_circuit_breaker_and_proc_status_parsing(tmp_path: Path) -> None:
    fake_proc = tmp_path / "proc"
    (fake_proc / "1234").mkdir(parents=True)
    # 2.75 GiB = 2883584 kB
    (fake_proc / "1234" / "status").write_text("Name:\tmb_warband_linu\nVmSize:\t 2883584 kB\n", encoding="utf-8")

    assert parse_vmsize_kb("VmSize:\t 1048576 kB\n") == 1048576
    gib = read_process_vmsize_gib(1234, proc_root=fake_proc)
    assert gib is not None and abs(gib - 2.75) < 0.01

    cb = MemoryCircuitBreaker(vm_limit_gib=2.6, max_days_per_process=30)
    assert cb.evaluate(current_day=10, vm_size_gib=1.8).should_restart is False

    dec_vm = cb.evaluate(current_day=10, vm_size_gib=gib)
    assert dec_vm.should_restart is True and "VMSIZE_LIMIT_EXCEEDED" in dec_vm.reason

    dec_day = cb.evaluate(current_day=30, vm_size_gib=1.5)
    assert dec_day.should_restart is True and "PERIODIC_DAY_LIMIT" in dec_day.reason

    cb.record_restart(30)
    assert cb.evaluate(current_day=45, vm_size_gib=1.5).should_restart is False


# ---------------------------------------------------------------------------
# 5. sg00-sg08 9-slot savegame rotator + F12 trigger
# ---------------------------------------------------------------------------
def test_savegame_rotator_ring_milestones_and_restore(tmp_path: Path) -> None:
    save_dir = tmp_path / "Savegames" / "MyMod"
    archive_dir = tmp_path / "archive"
    save_dir.mkdir(parents=True)

    rotator = SavegameRotator(save_dir=save_dir, archive_dir=archive_dir)
    xdotool_calls: list[list[str]] = []
    fake_time = [0.0]

    def fake_runner(cmd, **kwargs):
        xdotool_calls.append(list(cmd))
        # Simulate game writing sg00.sav on F12
        rotator.quicksave_path.write_bytes(b"WARBAND_SAV_" + str(len(xdotool_calls)).encode())
        t = 1_700_000_000 + len(xdotool_calls) * 10
        import os as _os
        _os.utime(rotator.quicksave_path, (t, t))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_sleep(dt: float) -> None:
        fake_time[0] += dt

    # Run 10 rotations to verify 9-slot wraparound (slot 9 wraps to sg00.sav) + Day 30 milestone
    results = []
    for idx in range(10):
        day = 30 if idx == 2 else (idx + 1) * 4
        res = rotator.trigger_and_rotate(
            display=":99",
            game_day=day,
            stable_seconds=0.4,
            timeout_seconds=5.0,
            runner=fake_runner,
            sleep_fn=fake_sleep,
            clock_fn=lambda: fake_time[0],
        )
        results.append(res)

    assert len(xdotool_calls) == 10
    assert xdotool_calls[0] == ["xdotool", "key", "F12"]
    assert results[0].slot_index == 0
    assert results[8].slot_index == 8
    assert results[9].slot_index == 0  # ring wraparound
    assert results[2].milestone_path is not None
    assert results[2].milestone_path.name == "day_030.sav"

    # Restore Day 30 milestone back into sg00.sav
    restored = rotator.restore_to_slot0(results[2].milestone_path)
    assert restored == rotator.quicksave_path
    assert restored.read_bytes() == b"WARBAND_SAV_3"


# ---------------------------------------------------------------------------
# 6. gdb --batch forensics & 30s heartbeat watchdog
# ---------------------------------------------------------------------------
def test_gdb_commands_triage_and_30s_watchdog(tmp_path: Path) -> None:
    assert "thread apply all bt" in build_gdb_run_command("./mb_warband_linux")
    assert "-p" in build_gdb_attach_command(4321)
    assert "core.4321" in build_gdb_core_command("./mb_warband_linux", "core.4321")

    assert classify_crash_backtrace("malloc_consolidate(): unaligned fastbin chunk detected") == "GLIBC_HEAP_CORRUPTION"
    assert classify_crash_backtrace("#0 in libfmodex.so") == "EXTERNAL_LIB_FMOD_CURL"
    assert classify_crash_backtrace("#0 in llvmpipe_draw_vbo () from libGL.so") == "OPENGL_MESA_DRIVER"
    assert classify_crash_backtrace("Program received signal SIGSEGV in mb_warband_linux") == "ENGINE_NULL_DEREF"

    now = [0.0]
    wd = HeartbeatWatchdog(timeout_seconds=30.0, clock_fn=lambda: now[0])
    wd.record_heartbeat(game_day=12)

    now[0] = 10.0
    healthy = wd.check_and_handle(pid=9999, forensics_dir=tmp_path / "forensics")
    assert healthy.triggered is False and healthy.classification == "HEALTHY"

    # Stall past 30s -> must execute Screenshot -> GDB attach -> SIGABRT in exact order
    now[0] = 35.0
    events: list[str] = []

    def fake_capture(out_path: Path) -> Path:
        events.append("screenshot")
        out_path.write_bytes(b"PNG")
        return out_path

    def fake_gdb(cmd, **kwargs):
        events.append("gdb")
        return subprocess.CompletedProcess(cmd, 0, "Thread 1: stuck in modal loop\n", "")

    def fake_kill(pid: int, sig: int) -> None:
        events.append(f"kill:{pid}:{sig}")

    report = wd.check_and_handle(
        pid=9999,
        forensics_dir=tmp_path / "forensics",
        capture_screenshot_fn=fake_capture,
        gdb_runner=fake_gdb,
        kill_fn=fake_kill,
    )
    assert report.triggered is True
    assert report.classification == "HANG_OR_MODAL_BLOCK"
    assert report.signal_sent == int(signal.SIGABRT)
    assert events == ["screenshot", "gdb", f"kill:9999:{int(signal.SIGABRT)}"]
    assert report.backtrace_path is not None and "modal loop" in report.backtrace_path.read_text(encoding="utf-8")
