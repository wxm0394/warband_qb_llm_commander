# Mounting into a Warband Module System

This directory provides a **drop-in Python 3 W.R.E.C.K. plugin** (`plugin_llm_commander.py`) plus reference constant/skeleton files compatible with **pure Native Linux Mount & Blade: Warband 1.171/1.174** (zero WSE2 required; `LLM_ENABLE_WSE2_HOOKS = 0`).

## Recommended: Non-Invasive W.R.E.C.K. Plugin Mount

1. Copy `module_system/plugin_llm_commander.py` into your W.R.E.C.K. Module System root directory (alongside `module_info.py`) or into W.R.E.C.K.'s `system/` directory.
2. Add one line at the bottom of `module_info.py`:
   ```python
   import plugin_llm_commander
   ```
3. Compile your module with Python 3 W.R.E.C.K. (`python3 compile.py`).

What `plugin_llm_commander.py` automatically handles during `preprocess_entities(glob)`:
- **Battlefield Telemetry (`llm_collect_and_request_tick`)**: Iterates live human agents via `try_for_agents`, aggregates AI/enemy division counts, centroids, infantry/cavalry distances (`get_distance_between_positions_in_meters`), and alive-ratio morale, then sends a non-blocking `send_message_to_url(..., 0)` request to `http://127.0.0.1:8080/wb/tick`.
- **High-Register Protection (`game_receive_url_response`)**: Wraps any existing `game_receive_url_response` script non-invasively, validates `num_integers == 15`, `num_strings == 0`, `reg0 == 1`, monotonic `seq`, and `0 <= src <= 2`, and immediately snapshots `reg0..reg14` into W.R.E.C.K. high registers `reg96..reg110` before invoking `script_llm_dispatch_url_response`. Unmatched URL callbacks transparently fall through to the mod's original handler.
- **Fixed-Point Coordinates & Ground Snap (`llm_apply_division_order`)**: Explicitly sets `set_fixed_point_multiplier, 100`, converts integer meters (`-500..500`) to centimeters (`* 100`), snaps Z via `position_set_z_to_ground_level`, and dispatches Native `team_set_order_position` + `team_give_order`.
- **Native AI Suppression (`quick_battle_battle`)**: Prepends `(neq, "$g_llm_native_tactic_suppressed", 1)` to any trigger calling `battle_tactic_apply` and appends the init + 2.0s tick triggers.

## Division Mapping

Protocol slots (`d0..d3`) map to Native Warband `grc_*` divisions by default:

| Protocol Slot | Role | Default Native Division |
| :--- | :--- | :--- |
| `d0` (`reg99..101`) | Line Infantry | `grc_infantry` (`0`) |
| `d1` (`reg102..104`) | Cavalry | `grc_cavalry` (`2`) |
| `d2` (`reg105..107`) | Skirmishers / Archers | `grc_archers` (`1`) |
| `d3` (`reg108..110`) | Artillery | Custom division `3` |

If your mod remaps divisions (for example, 1815 custom classes), edit the four `LLM_GRC_*` constants near the top of `plugin_llm_commander.py`.

## Start the Local Gateway

```bash
uvicorn gateway.app:app --host 127.0.0.1 --port 8080
```
