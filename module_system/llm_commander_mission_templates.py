"""Quick Battle mission template trigger skeletons with native AI suppression."""

from __future__ import annotations

from llm_commander_constants import LLM_ENABLE_WSE2_HOOKS, LLM_TICK_INTERVAL_S

# Warband trigger tuple structure:
# (check_interval, delay_interval, rearm_interval, condition_block, consequence_block)
LLM_QB_TRIGGERS = [
    # ti_before_mission_start: initialize state and suppress native battle_tactic_apply
    (
        "ti_before_mission_start",
        0,
        0,
        [],
        [
            ("assign", "$g_llm_commander_enabled", 1),
            ("assign", "$g_llm_last_seq", 0),
            ("assign", "$g_llm_ai_team", 1),
            ("assign", "$g_llm_native_tactic_suppressed", 1),
        ],
    ),
    # Periodic non-blocking HTTP tick to local FastAPI proxy
    (
        LLM_TICK_INTERVAL_S,
        0,
        0,
        [
            ("eq", "$g_llm_commander_enabled", 1),
        ],
        [
            ("val_add", "$g_llm_last_seq", 1),
            ("assign", "reg1", "$g_llm_last_seq"),
            ("call_script", "script_llm_request_tick"),
        ],
    ),
]

# Guard condition to insert at the top of the existing quick_battle_battle
# native battle_tactic_apply trigger so native AI does not override LLM orders.
NATIVE_AI_SUPPRESSION_CONDITION = [
    ("neq", "$g_llm_native_tactic_suppressed", 1),
]

USE_WSE2_OPTIONAL_HOOKS = LLM_ENABLE_WSE2_HOOKS == 1
