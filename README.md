# warband_qb_llm_commander

Zero-WSE2, Native Linux *Mount & Blade: Warband* (1.171/1.174) Quick Battle LLM opponent commander driven over a local HTTP proxy (`127.0.0.1:8080`).

## Architecture

1. **Warband Native Module System (`module_system/`)**
   - Uses only built-in Native operations: `send_message_to_url(..., 0)`, `script_game_receive_url_response`, `team_give_order`, and `team_set_order_position`.
   - Suppresses native `battle_tactic_apply` in Quick Battle triggers so the LLM commander owns AI division orders.
   - `LLM_ENABLE_WSE2_HOOKS = 0` by default for pure Linux Native compatibility while remaining WSE2-safe.
2. **Local FastAPI Gateway (`gateway/`)**
   - Runs on `127.0.0.1:8080` and reads API keys from `config.json` or environment variables (avoiding Warband's `create_text_box_overlay` clipboard-paste limitations).
   - `GET /health` — liveness and scheduler status.
   - `GET /config` — active configuration with masked API key.
   - `GET /wb/tick` — non-blocking `latest-wins` endpoint returning cached/fallback orders immediately while dispatching async LLM calls in the background and discarding stale `seq` responses.
3. **15-Field Wire Protocol (`reg0..reg14`)**
   - Default single-line `|`-delimited integer response:
     `version|seq|src|d0_cmd|d0_x|d0_y|d1_cmd|d1_x|d1_y|d2_cmd|d2_x|d2_y|d3_cmd|d3_x|d3_y`
   - `src`: `0` = `FALLBACK`, `1` = `LLM_LIVE`, `2` = `LLM_CACHED`.
   - Divisions: `d0` Line Infantry, `d1` Cavalry, `d2` Skirmishers, `d3` Artillery.
   - Debug formats: `fmt=csv` and `fmt=json`.
4. **Deterministic 1815 Fallback Commander**
   - Automatically takes over when the LLM is disabled, unconfigured, timed out, or returns invalid JSON:
     - `FORM_SQUARE` for line infantry against nearby cavalry (`enemy_cav_dist <= 35`).
     - `VOLLEY_LINE` inside effective musket range (`enemy_inf_dist <= 120`).
     - Skirmisher screen ahead of the line.
     - Artillery held in the rear with firing line coordinates.

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.json config.json
# Edit config.json with your OpenAI-compatible llm_base_url, llm_api_key, and llm_model
uvicorn gateway.app:app --host 127.0.0.1 --port 8080
```

Verify locally:

```bash
curl "http://127.0.0.1:8080/health"
curl "http://127.0.0.1:8080/wb/tick?seq=1&inf_n=80&cav_n=20&skirm_n=24&art_n=8&e_inf_n=80&e_cav_n=24&e_inf_dist=95&e_cav_dist=30&fmt=pipe"
```

## Module System Integration

See [`module_system/README_MOUNT.md`](module_system/README_MOUNT.md) for wiring the Python snippet files into a Quick Battle module.

## Development & Tests

```bash
python3 -m pytest -v
python3 -m py_compile module_system/*.py
```
