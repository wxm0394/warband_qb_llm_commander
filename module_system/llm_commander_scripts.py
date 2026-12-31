"""DEPRECATED: Legacy Module System script skeletons for Warband Quick Battle LLM Commander.

Use `module_system/plugin_llm_commander.py` instead for the maintained, compilable
W.R.E.C.K. plugin implementation.

Native-only operations used:
- send_message_to_url (mode 0 = integer register response)
- script_game_receive_url_response (reg0..reg14)
- team_give_order
- team_set_order_position
"""

from __future__ import annotations

try:
    from .llm_commander_constants import (
        LLM_CMD_ADVANCE,
        LLM_CMD_CHARGE,
        LLM_CMD_FALL_BACK,
        LLM_CMD_FLANK_LEFT,
        LLM_CMD_FLANK_RIGHT,
        LLM_CMD_FORM_SQUARE,
        LLM_CMD_HOLD,
        LLM_CMD_SCREEN,
        LLM_CMD_STAND_GROUND,
        LLM_CMD_VOLLEY_LINE,
        LLM_ENABLE_WSE2_HOOKS,
        LLM_FIXED_POINT_MULTIPLIER,
        LLM_GATEWAY_URL,
        LLM_NATIVE_GRC_ARTILLERY,
        LLM_NATIVE_GRC_CAVALRY,
        LLM_NATIVE_GRC_INFANTRY,
        LLM_NATIVE_GRC_SKIRMISHERS,
        LLM_PROTOCOL_VERSION,
    )
except ImportError:
    from llm_commander_constants import (
        LLM_CMD_ADVANCE,
        LLM_CMD_CHARGE,
        LLM_CMD_FALL_BACK,
        LLM_CMD_FLANK_LEFT,
        LLM_CMD_FLANK_RIGHT,
        LLM_CMD_FORM_SQUARE,
        LLM_CMD_HOLD,
        LLM_CMD_SCREEN,
        LLM_CMD_STAND_GROUND,
        LLM_CMD_VOLLEY_LINE,
        LLM_ENABLE_WSE2_HOOKS,
        LLM_FIXED_POINT_MULTIPLIER,
        LLM_GATEWAY_URL,
        LLM_NATIVE_GRC_ARTILLERY,
        LLM_NATIVE_GRC_CAVALRY,
        LLM_NATIVE_GRC_INFANTRY,
        LLM_NATIVE_GRC_SKIRMISHERS,
        LLM_PROTOCOL_VERSION,
    )

# Symbolic tuple definitions mirroring Warband module_scripts.py conventions.
LLM_COMMANDER_SCRIPTS = [
    (
        "llm_request_tick",
        [
            # Builds query string for:
            # {LLM_GATEWAY_URL}?seq={reg1}&inf_n={reg2}&cav_n={reg3}&skirm_n={reg4}&art_n={reg5}
            ("str_store_string", "s1", f"@{LLM_GATEWAY_URL}?seq={{reg1}}&fmt=pipe"),
            ("send_message_to_url", "s1", 0),
        ],
    ),
    (
        "game_receive_url_response",
        [
            # reg0 = version, reg1 = seq, reg2 = src
            # reg3..reg5   = d0 (cmd, x, y)
            # reg6..reg8   = d1 (cmd, x, y)
            # reg9..reg11  = d2 (cmd, x, y)
            # reg12..reg14 = d3 (cmd, x, y)
            ("store_script_param", ":num_integers", 1),
            ("store_script_param", ":num_strings", 2),
            ("eq", ":num_integers", 15),
            ("eq", "reg0", LLM_PROTOCOL_VERSION),
            ("assign", "$g_llm_applied_seq", "reg1"),
            ("assign", "$g_llm_last_src", "reg2"),
            ("call_script", "script_llm_apply_division_order", "$g_llm_ai_team", LLM_NATIVE_GRC_INFANTRY, "reg3", "reg4", "reg5"),
            ("call_script", "script_llm_apply_division_order", "$g_llm_ai_team", LLM_NATIVE_GRC_CAVALRY, "reg6", "reg7", "reg8"),
            ("call_script", "script_llm_apply_division_order", "$g_llm_ai_team", LLM_NATIVE_GRC_SKIRMISHERS, "reg9", "reg10", "reg11"),
            ("call_script", "script_llm_apply_division_order", "$g_llm_ai_team", LLM_NATIVE_GRC_ARTILLERY, "reg12", "reg13", "reg14"),
        ],
    ),
    (
        "llm_apply_division_order",
        [
            ("store_script_param", ":team", 1),
            ("store_script_param", ":division", 2),
            ("store_script_param", ":cmd", 3),
            ("store_script_param", ":target_x", 4),
            ("store_script_param", ":target_y", 5),
            # Convert integer meters (target_x, target_y) into fixed-point cm scene pos1
            ("set_fixed_point_multiplier", LLM_FIXED_POINT_MULTIPLIER),
            ("val_mul", ":target_x", 100),
            ("val_mul", ":target_y", 100),
            ("init_position", "pos1"),
            ("position_set_x", "pos1", ":target_x"),
            ("position_set_y", "pos1", ":target_y"),
            ("position_set_z_to_ground_level", "pos1"),
            # Dispatch using Native team_give_order / team_set_order_position
            ("try_begin",),
            ("eq", ":cmd", LLM_CMD_CHARGE),
            ("team_give_order", ":team", ":division", "mordr_charge"),
            ("else_try",),
            ("eq", ":cmd", LLM_CMD_ADVANCE),
            ("team_set_order_position", ":team", ":division", "pos1"),
            ("team_give_order", ":team", ":division", "mordr_advance"),
            ("else_try",),
            ("eq", ":cmd", LLM_CMD_FALL_BACK),
            ("team_set_order_position", ":team", ":division", "pos1"),
            ("team_give_order", ":team", ":division", "mordr_fall_back"),
            ("else_try",),
            ("eq", ":cmd", LLM_CMD_STAND_GROUND),
            ("team_give_order", ":team", ":division", "mordr_stand_ground"),
            ("else_try",),
            ("eq", ":cmd", LLM_CMD_FORM_SQUARE),
            ("team_set_order_position", ":team", ":division", "pos1"),
            ("team_give_order", ":team", ":division", "mordr_hold"),
            ("team_give_order", ":team", ":division", "mordr_stand_closer"),
            ("else_try",),
            ("eq", ":cmd", LLM_CMD_VOLLEY_LINE),
            ("team_set_order_position", ":team", ":division", "pos1"),
            ("team_give_order", ":team", ":division", "mordr_hold"),
            ("team_give_order", ":team", ":division", "mordr_fire_at_will"),
            ("else_try",),
            ("eq", ":cmd", LLM_CMD_SCREEN),
            ("team_set_order_position", ":team", ":division", "pos1"),
            ("team_give_order", ":team", ":division", "mordr_spread_out"),
            ("else_try",),
            ("this_or_next|eq", ":cmd", LLM_CMD_FLANK_LEFT),
            ("eq", ":cmd", LLM_CMD_FLANK_RIGHT),
            ("team_set_order_position", ":team", ":division", "pos1"),
            ("team_give_order", ":team", ":division", "mordr_hold"),
            ("else_try",),
            ("eq", ":cmd", LLM_CMD_HOLD),
            ("team_set_order_position", ":team", ":division", "pos1"),
            ("team_give_order", ":team", ":division", "mordr_hold"),
            ("try_end",),
        ],
    ),
]


def wse2_hooks_enabled() -> bool:
    return LLM_ENABLE_WSE2_HOOKS == 1
