# Mounting into a Warband Module System

These files are standalone, syntax-checked Python skeletons compatible with **pure Native Linux Mount & Blade: Warband 1.171/1.174** (zero WSE2 required; `LLM_ENABLE_WSE2_HOOKS = 0`).

## Steps

1. **`module_constants.py`**
   - Import or copy all constants from `llm_commander_constants.py`.
   - Keep `LLM_ENABLE_WSE2_HOOKS = 0` for Native Linux builds.
2. **`module_scripts.py`**
   - Merge `LLM_COMMANDER_SCRIPTS` from `llm_commander_scripts.py`.
   - `script_game_receive_url_response` receives the 15-field `|`-delimited integer response into `reg0..reg14` when invoked by `send_message_to_url(..., 0)`.
   - `script_llm_apply_division_order` maps each `OrderCode` to Native `team_give_order` and `team_set_order_position`.
3. **`module_mission_templates.py`**
   - Attach `LLM_QB_TRIGGERS` from `llm_commander_mission_templates.py` to your `quick_battle_battle` mission template.
   - Gate or disable the native `battle_tactic_apply` trigger so the LLM gateway owns AI orders.
4. **Local Gateway**
   - Start the gateway on `127.0.0.1:8080` before launching Quick Battle:
     `uvicorn gateway.app:app --host 127.0.0.1 --port 8080`
