# warband_qb_llm_commander

Zero-WSE2, Pure Native Linux *Mount & Blade: Warband* (1.171/1.174) Quick Battle LLM opponent commander and **Pure Native Linux AutoQA Framework (Stage 1 + Stage 2)**.

## Architecture

1. **Warband Native Module System & W.R.E.C.K. Plugins (`module_system/`)**
   - `plugin_llm_commander.py`: single-file compilable Python 3 W.R.E.C.K. plugin for Quick Battle AI command (`try_for_agents` telemetry, `set_fixed_point_multiplier(100)` + `position_set_z_to_ground_level`, `reg0..reg14 -> reg96..reg110` protection, `LLM_ENABLE_WSE2_HOOKS = 0`).
   - `plugin_autotest_harness.py`: single-file compilable Python 3 W.R.E.C.K. 365-day AutoQA harness (`MAGIC_HEADER = 900101`, `HAS_MORE_FLAG` queue drain via `GET /pull`, `rest_for_hours` fast-forward, overworld patrol, mission 90s timeout & heartbeat watchdogs, `mt_autotest_studio` placeholder).
2. **Local FastAPI Gateways (`gateway/`, `autoqa/ipc_controller.py`)**
   - `gateway/`: Quick Battle LLM proxy (`127.0.0.1:8080`, `/health`, `/config`, non-blocking `latest-wins` `/wb/tick`, 15-field `reg0..reg14` wire protocol, deterministic 1815 fallback).
   - `autoqa/ipc_controller.py`: AutoQA bidirectional HTTP controller (`127.0.0.1:8090`, `/heartbeat`, `/pull`, `/enqueue`, `/status`, explicit `Content-Length`, 6-field `MAGIC_HEADER|CMD_ID|HAS_MORE_FLAG|arg0|arg1|arg2`, 365-day `CampaignStressPlanner`).
3. **Stage 1: 32-bit Headless Baseline & Static Pre-Flight (`docker/warband-32bit/`, `autoqa/`)**
   - `docker/warband-32bit/`: `debian:bookworm-slim` multi-arch `i386` container for GOG DRM-Free `mb_warband_linux`, ALSA null PCM, bundled `libSDL2-2.0.so.0` quarantine, deterministic `ldd` ELFCLASS32 gate, Xvfb launch.
   - `autoqa/config_gen.py`: launcher-free `$HOME/.mbwarband/{last_module_warband,language.txt,rgl_config.txt}` (`logic_stress` & `studio_visual`).
   - `autoqa/sourcemap.py`: Python 3 AST `build_sourcemap.json` generator + `rgl_log.txt` 0-indexed `LINE NO` reverse resolver.
   - `autoqa/static_audit.py`: 6-class static pre-flight audit (broken BRF/TXT refs, ghost materials, `module.ini`, Linux case-sensitivity & `font.dds` DXT5, binary DDS headers/orphans, `GLShaders/techniques.xml` vs `GLShadersOptimized/*.glsl`, skinning shaders).
4. **Stage 2: Case-Insensitive Storage, 365-Day Stress Loop & Forensics (`scripts/`, `autoqa/`)**
   - `scripts/setup_casefold_storage.sh`: OpenZFS `casesensitivity=insensitive` clones and standalone `ext4 -O casefold` loopback bind-mounts (strictly blocking `/var/lib/docker` `overlay2` conflicts).
   - `autoqa/memory_guard.py`: `/proc/<pid>/status` `VmSize > 2.6 GiB` and 30-day periodic cold-restart circuit breaker.
   - `autoqa/save_rotator.py`: `sg00.sav`–`sg08.sav` 9-slot ring buffer, permanent Day 30/90/180/365 milestone archives, `xdotool key F12` + stability verification, atomic slot-0 restore.
   - `autoqa/watchdog.py`: `gdb --batch` launch/attach/core wrappers, stripped 32-bit backtrace triage, and 30-second heartbeat watchdog (`HANG_OR_MODAL_BLOCK`).

## Development & Tests

```bash
python3 -m pytest -v
python3 -m py_compile module_system/*.py autoqa/*.py
bash -n docker/warband-32bit/entrypoint.sh scripts/setup_casefold_storage.sh
```
