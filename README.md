# warband_qb_llm_commander

Zero-WSE2, Pure Native Linux *Mount & Blade: Warband* (1.171/1.174) Quick Battle LLM opponent commander and **Complete 4-Stage Pure Native Linux AutoQA Framework**.

## Architecture

1. **Warband Native Module System & W.R.E.C.K. Plugins (`module_system/`)**
   - `plugin_llm_commander.py`: single-file compilable Python 3 W.R.E.C.K. plugin for Quick Battle AI command (`try_for_agents` telemetry, `set_fixed_point_multiplier(100)` + `position_set_z_to_ground_level`, `reg0..reg14 -> reg96..reg110` protection, `LLM_ENABLE_WSE2_HOOKS = 0`).
   - `plugin_autotest_harness.py`: single-file compilable Python 3 W.R.E.C.K. 365-day AutoQA & 4-view studio harness (`MAGIC_HEADER = 900101`, `HAS_MORE_FLAG` queue drain via `GET /pull`, `rest_for_hours` fast-forward, overworld patrol, mission 90s timeout & heartbeat watchdogs, `mt_autotest_studio` 4-view camera orbit).
2. **Local FastAPI Gateways (`gateway/`, `autoqa/ipc_controller.py`)**
   - `gateway/`: Quick Battle LLM proxy (`127.0.0.1:8080`, `/health`, `/config`, non-blocking `latest-wins` `/wb/tick`, 15-field `reg0..reg14` wire protocol, deterministic 1815 fallback).
   - `autoqa/ipc_controller.py`: AutoQA bidirectional HTTP controller (`127.0.0.1:8090`, `/heartbeat`, `/pull`, `/enqueue`, `/status`, explicit `Content-Length`, 6-field `MAGIC_HEADER|CMD_ID|HAS_MORE_FLAG|arg0|arg1|arg2`, 365-day `CampaignStressPlanner`).
3. **Stage 1 — 32-bit Headless Baseline & Static Pre-Flight (`docker/warband-32bit/`, `autoqa/`)**
   - `docker/warband-32bit/`: `debian:bookworm-slim` multi-arch `i386` container for GOG DRM-Free `mb_warband_linux`, ALSA null PCM, bundled `libSDL2-2.0.so.0` quarantine, deterministic `ldd` ELFCLASS32 gate, Xvfb launch.
   - `autoqa/{config_gen,sourcemap,static_audit,cli}.py`: launcher-free silent config (`logic_stress` / `studio_visual`), Python 3 AST `build_sourcemap.json` + `rgl_log.txt` resolver, 6-class OpenBRF/DDS/case/font/GLShader static audit.
4. **Stage 2 — Case-Insensitive Storage, 365-Day Stress Loop & Forensics (`scripts/`, `autoqa/`)**
   - `scripts/setup_casefold_storage.sh`: OpenZFS `casesensitivity=insensitive` clones & standalone `ext4 -O casefold` loopback bind-mounts (strictly blocking `/var/lib/docker` `overlay2` conflicts).
   - `autoqa/{memory_guard,save_rotator,watchdog}.py`: `VmSize > 2.6 GiB` & 30-day circuit breaker, `sg00.sav`–`sg08.sav` 9-slot `F12` ring rotator + Day 30/90/180/365 milestone archive, `gdb --batch` crash triage + 30s heartbeat watchdog.
5. **Stage 3 — GPU VirtualGL EGL Studio, Visual Funnel & Bug Tickets (`docker/warband-gpu-egl/`, `autoqa/`)**
   - `docker/warband-gpu-egl/`: `Xvfb + 32-bit VirtualGL (EGL)` GPU studio container with `libvglfaker.so` check and optional `h264_vaapi` rolling capture.
   - `autoqa/{studio_capture,visual_funnel,bug_ticket}.py`: MIT-SHM capture & 2x2 4-view contact sheet, 3-stage CV/OCR/VLM funnel (`>= 2` views consensus), two-stage structured JSON `BugTicket` synthesizer.
6. **Stage 4 — Six-Gate Anti-Reward-Hacking AI Repair Verifier (`autoqa/`)**
   - `autoqa/{repair_gates,campaign_invariants,patch_verifier}.py`: Gate 1 Immutable Harness (path allowlist + SHA-256), Gate 2 AST/Diff Anti-Tamper Guard (hollowed scripts, dead code, entity drops, hardcoded bypasses, font/shader deletions), Gate 3 cleanroom rebuild & static audit, Gate 4 dual-track Repro + Holdout verification, Gate 5 365-day campaign liveness & `exec_count > 0`, Gate 6 lawful `ESCALATE_UNFIXABLE` escape hatch.

## Development & Tests

```bash
python3 -m pytest -v
python3 -m py_compile module_system/*.py autoqa/*.py
bash -n docker/warband-32bit/entrypoint.sh docker/warband-gpu-egl/entrypoint.sh scripts/setup_casefold_storage.sh
```

## End-to-End Orchestration, Multi-Mod Compose & OpenBRF Redux Builder

- `autoqa/orchestrator.py`: Closed-loop `AutoQARepairOrchestrator` + `CodingAgentClient` connecting `BugTicket` -> AI Coding Agent unified diff -> `SixGatePatchVerifier` with rejection-feedback retries and lawful Gate 6 `ESCALATE_UNFIXABLE` escalation (`python -m autoqa.cli run-repair-loop`).
- `docker-compose.autoqa.yml`: Multi-mod concurrent isolation stack (`ipc-controller`, `warband-stress-worker`, `warband-studio-gpu` with VirtualGL EGL `/dev/dri`, and `openbrf-static-audit`) using read-only game/harness mounts and isolated `$HOME` + casefold bind mounts.
- `docker/openbrf-redux/Dockerfile` & `scripts/build_openbrf_redux.sh`: 64-bit native Linux OpenBRF Redux build recipe for headless `openbrf --dump` static pre-flight auditing.
- `autoqa/autoplay_session.py`: Unattended X11 `xdotool` main-menu save loader & dialog advancer, JSONL telemetry + periodic CV/OCR frame recorder, optional AI policy `/enqueue` hook, and end-of-session `session_report.json` + `bug_ticket.json` synthesizer (`python -m autoqa.cli autoplay-session`).
- `scripts/up.sh`: One-click launcher automating `.env` bootstrap, host `video`/`render` GID detection, GPU preflight, Docker Compose (`--mode gpu-studio|stress`) or local Python IPC+Gateway (`--mode local`), optional Quick Battle LLM Gateway (`--with-gateway`), optional unattended autoplay (`--with-autoplay`), `--status`, and `--down`.
