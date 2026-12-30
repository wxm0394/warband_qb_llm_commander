# warband_qb_llm_commander

Zero-WSE2, Pure Native Linux *Mount & Blade: Warband* (1.171/1.174) Quick Battle LLM opponent commander and **Stage 1 Headless AutoQA Pre-Flight Gate** (`docker/warband-32bit/` + `autoqa/`).

## Architecture

1. **Warband Native Module System & W.R.E.C.K. Plugin (`module_system/`)**
   - `plugin_llm_commander.py`: single-file compilable Python 3 W.R.E.C.K. plugin (`preprocess_entities(glob)`) using only Native 1.171/1.174 opcodes (`send_message_to_url`, `game_receive_url_response`, `team_give_order`, `team_set_order_position`), with full `try_for_agents` telemetry, `set_fixed_point_multiplier(100)` + `position_set_z_to_ground_level`, and `reg0..reg14 -> reg96..reg110` high-register protection.
   - `LLM_ENABLE_WSE2_HOOKS = 0` by default for pure Linux Native compatibility while remaining WSE2-safe.
2. **Local FastAPI Gateway (`gateway/`)**
   - Runs on `127.0.0.1:8080` and reads API keys from `config.json` or environment variables.
   - `GET /health`, masked `GET /config`, and non-blocking `latest-wins` `GET /wb/tick` returning 15-field `|`-delimited integers (`reg0..reg14`) with a deterministic 1815 fallback commander.
3. **Stage 1 Pure Native Linux 32-bit Headless Baseline & Static Pre-Flight (`docker/warband-32bit/`, `autoqa/`)**
   - `docker/warband-32bit/`: `debian:bookworm-slim` multi-arch `i386` container for GOG DRM-Free `mb_warband_linux`, ALSA null PCM, bundled `libSDL2-2.0.so.0` quarantine, deterministic `ldd` ELFCLASS32 gate, and Xvfb launch (no `mbw_config_linux` / Qt dependencies).
   - `autoqa/config_gen.py`: launcher-free `$HOME/.mbwarband/{last_module_warband,language.txt,rgl_config.txt}` generator (`logic_stress` & `studio_visual` profiles).
   - `autoqa/sourcemap.py`: Python 3 AST `build_sourcemap.json` generator and `rgl_log.txt` 0-indexed `LINE NO` reverse resolver with benign warning filtering.
   - `autoqa/static_audit.py`: 6-class static pre-flight audit (broken BRF/TXT refs & ghost materials, `module.ini` load order, strict Linux case-sensitivity & `font.dds` DXT5 check, binary DDS header/mipmap/orphan audit, `GLShaders/techniques.xml` vs `GLShadersOptimized/*.glsl` redline + `.fx` `SHADER_PORT_MISSING`, skinning shader match).

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
uvicorn gateway.app:app --host 127.0.0.1 --port 8080
```

Stage 1 AutoQA CLI examples:

```bash
python3 -m autoqa.cli gen-config --home-dir /tmp/wb-home --module Native --profile logic_stress
python3 -m autoqa.cli build-sourcemap --ms-dir /path/to/Module_system --out build_sourcemap.json
python3 -m autoqa.cli parse-log --log /path/to/rgl_log.txt --sourcemap build_sourcemap.json
python3 -m autoqa.cli static-audit --mod-dir /path/to/Modules/MyMod --openbrf-dump dump.txt
```

## Development & Tests

```bash
python3 -m pytest -v
python3 -m py_compile module_system/*.py autoqa/*.py
bash -n docker/warband-32bit/entrypoint.sh
```
