"""Compilable Python 3 W.R.E.C.K. plugin for zero-WSE2 Native Linux Warband QB LLM Commander.

Drop this file into a W.R.E.C.K.-enabled Module System directory (or `system/`)
and add `import plugin_llm_commander` at the bottom of `module_info.py`.

Key guarantees:
- Zero WSE2 dependency (`LLM_ENABLE_WSE2_HOOKS = 0`); pure Native 1.171/1.174 opcodes.
- Non-invasive injection via `preprocess_entities(glob)`:
  * Wraps existing `game_receive_url_response` (or creates one) without breaking mod logic.
  * Gates native `battle_tactic_apply` inside `quick_battle_battle` and appends LLM triggers.
- Full `try_for_agents` battlefield state aggregation (counts, centroids, distances, morale).
- Explicit fixed-point conversion (`set_fixed_point_multiplier, 100`) and ground-level Z snap.
- Register protection: snapshots `reg0..reg14` into W.R.E.C.K. high registers `reg96..reg110`
  before any `call_script`, and uses `pos96..pos98` for geometry math.
"""

from compiler import *  # noqa: F401, F403

register_plugin(__name__)

# ---------------------------------------------------------------------------
# Configuration constants (self-contained for single-file W.R.E.C.K. drop-in)
# ---------------------------------------------------------------------------
LLM_ENABLE_WSE2_HOOKS = 0

LLM_PROTOCOL_VERSION = 1
LLM_PROTOCOL_FIELD_COUNT = 15

LLM_GATEWAY_URL = "http://127.0.0.1:8080/wb/tick"
LLM_TICK_INTERVAL_S = 2.0

LLM_FIXED_POINT_MULTIPLIER = 100
LLM_COORD_MIN = -500
LLM_COORD_MAX = 500
LLM_DIST_MAX = 1000
LLM_NO_ENEMY_DIST = 999

# Order codes matching gateway.models.OrderCode
LLM_CMD_HOLD = 0
LLM_CMD_ADVANCE = 1
LLM_CMD_FALL_BACK = 2
LLM_CMD_CHARGE = 3
LLM_CMD_STAND_GROUND = 4
LLM_CMD_VOLLEY_LINE = 5
LLM_CMD_FORM_SQUARE = 6
LLM_CMD_SCREEN = 7
LLM_CMD_FLANK_LEFT = 8
LLM_CMD_FLANK_RIGHT = 9

# Native Warband division mapping:
# grc_infantry=0, grc_archers=1, grc_cavalry=2, custom class 4=3.
# Adjust these four constants if your mod remaps divisions (e.g. 1815 line/artillery).
LLM_GRC_INFANTRY = grc_infantry
LLM_GRC_CAVALRY = grc_cavalry
LLM_GRC_SKIRMISHERS = grc_archers
LLM_GRC_ARTILLERY = 3

# ---------------------------------------------------------------------------
# Top-level scripts (declared at module level so W.R.E.C.K. assigns script IDs)
# ---------------------------------------------------------------------------
scripts = [
    # Collect live battlefield state via try_for_agents and dispatch non-blocking HTTP tick.
    # Uses pos96..pos98 for geometry and reg48..reg63 + s63 (within Native {reg0..63} string
    # formatter guarantee, clear of reg0..reg47) right before send_message_to_url.
    (
        "llm_collect_and_request_tick",
        [
            (set_fixed_point_multiplier, LLM_FIXED_POINT_MULTIPLIER),
            (try_begin),
                (eq, "$g_llm_ai_team_detected", 0),
                (get_player_agent_no, ":player_agent"),
                (agent_is_active, ":player_agent"),
                (agent_get_team, ":player_team", ":player_agent"),
                (try_begin),
                    (eq, ":player_team", 1),
                    (assign, "$g_llm_ai_team", 0),
                (else_try),
                    (assign, "$g_llm_ai_team", 1),
                (try_end),
                (assign, "$g_llm_ai_team_detected", 1),
            (try_end),
            (assign, ":ai_team", "$g_llm_ai_team"),
            # Friendly (AI) counters & centroid accumulators (in integer meters)
            (assign, ":ai_total", 0),
            (assign, ":ai_sum_x", 0),
            (assign, ":ai_sum_y", 0),
            (assign, ":inf_n", 0),
            (assign, ":cav_n", 0),
            (assign, ":skirm_n", 0),
            (assign, ":art_n", 0),
            # Enemy counters & centroid accumulators (overall + infantry + cavalry)
            (assign, ":e_total", 0),
            (assign, ":e_sum_x", 0),
            (assign, ":e_sum_y", 0),
            (assign, ":e_inf_n", 0),
            (assign, ":e_cav_n", 0),
            (assign, ":e_skirm_n", 0),
            (assign, ":e_art_n", 0),
            (assign, ":e_inf_sum_x", 0),
            (assign, ":e_inf_sum_y", 0),
            (assign, ":e_cav_sum_x", 0),
            (assign, ":e_cav_sum_y", 0),
            (try_for_agents, ":agent_no"),
                (agent_is_alive, ":agent_no"),
                (agent_is_human, ":agent_no"),
                (agent_get_team, ":agent_team", ":agent_no"),
                (agent_get_division, ":agent_div", ":agent_no"),
                (agent_get_position, pos96, ":agent_no"),
                (position_get_x, ":ax", pos96),
                (position_get_y, ":ay", pos96),
                (val_div, ":ax", LLM_FIXED_POINT_MULTIPLIER),
                (val_div, ":ay", LLM_FIXED_POINT_MULTIPLIER),
                (try_begin),
                    (eq, ":agent_team", ":ai_team"),
                    (val_add, ":ai_total", 1),
                    (val_add, ":ai_sum_x", ":ax"),
                    (val_add, ":ai_sum_y", ":ay"),
                    (try_begin),
                        (eq, ":agent_div", LLM_GRC_INFANTRY),
                        (val_add, ":inf_n", 1),
                    (else_try),
                        (eq, ":agent_div", LLM_GRC_CAVALRY),
                        (val_add, ":cav_n", 1),
                    (else_try),
                        (eq, ":agent_div", LLM_GRC_SKIRMISHERS),
                        (val_add, ":skirm_n", 1),
                    (else_try),
                        (eq, ":agent_div", LLM_GRC_ARTILLERY),
                        (val_add, ":art_n", 1),
                    (else_try),
                        # Fallback: count any extra custom divisions into infantry
                        (val_add, ":inf_n", 1),
                    (try_end),
                (else_try),
                    (val_add, ":e_total", 1),
                    (val_add, ":e_sum_x", ":ax"),
                    (val_add, ":e_sum_y", ":ay"),
                    (try_begin),
                        (eq, ":agent_div", LLM_GRC_INFANTRY),
                        (val_add, ":e_inf_n", 1),
                        (val_add, ":e_inf_sum_x", ":ax"),
                        (val_add, ":e_inf_sum_y", ":ay"),
                    (else_try),
                        (eq, ":agent_div", LLM_GRC_CAVALRY),
                        (val_add, ":e_cav_n", 1),
                        (val_add, ":e_cav_sum_x", ":ax"),
                        (val_add, ":e_cav_sum_y", ":ay"),
                    (else_try),
                        (eq, ":agent_div", LLM_GRC_SKIRMISHERS),
                        (val_add, ":e_skirm_n", 1),
                    (else_try),
                        (eq, ":agent_div", LLM_GRC_ARTILLERY),
                        (val_add, ":e_art_n", 1),
                    (else_try),
                        (val_add, ":e_inf_n", 1),
                        (val_add, ":e_inf_sum_x", ":ax"),
                        (val_add, ":e_inf_sum_y", ":ay"),
                    (try_end),
                (try_end),
            (try_end),
            # Compute AI centroid (clamped to [-500, 500] meters)
            (assign, ":ai_x", 0),
            (assign, ":ai_y", 0),
            (try_begin),
                (gt, ":ai_total", 0),
                (assign, ":ai_x", ":ai_sum_x"),
                (val_div, ":ai_x", ":ai_total"),
                (assign, ":ai_y", ":ai_sum_y"),
                (val_div, ":ai_y", ":ai_total"),
            (try_end),
            (val_max, ":ai_x", LLM_COORD_MIN),
            (val_min, ":ai_x", LLM_COORD_MAX),
            (val_max, ":ai_y", LLM_COORD_MIN),
            (val_min, ":ai_y", LLM_COORD_MAX),
            # Compute Enemy centroid (clamped to [-500, 500] meters)
            (assign, ":enemy_x", 0),
            (assign, ":enemy_y", 150),
            (try_begin),
                (gt, ":e_total", 0),
                (assign, ":enemy_x", ":e_sum_x"),
                (val_div, ":enemy_x", ":e_total"),
                (assign, ":enemy_y", ":e_sum_y"),
                (val_div, ":enemy_y", ":e_total"),
            (try_end),
            (val_max, ":enemy_x", LLM_COORD_MIN),
            (val_min, ":enemy_x", LLM_COORD_MAX),
            (val_max, ":enemy_y", LLM_COORD_MIN),
            (val_min, ":enemy_y", LLM_COORD_MAX),
            # Build pos97 = AI centroid in fixed-point units for distance checks
            (assign, ":fp_ai_x", ":ai_x"),
            (assign, ":fp_ai_y", ":ai_y"),
            (val_mul, ":fp_ai_x", LLM_FIXED_POINT_MULTIPLIER),
            (val_mul, ":fp_ai_y", LLM_FIXED_POINT_MULTIPLIER),
            (init_position, pos97),
            (position_set_x, pos97, ":fp_ai_x"),
            (position_set_y, pos97, ":fp_ai_y"),
            # Distance to enemy infantry centroid
            (assign, ":e_inf_dist", LLM_NO_ENEMY_DIST),
            (try_begin),
                (gt, ":e_inf_n", 0),
                (assign, ":eix", ":e_inf_sum_x"),
                (val_div, ":eix", ":e_inf_n"),
                (assign, ":eiy", ":e_inf_sum_y"),
                (val_div, ":eiy", ":e_inf_n"),
                (val_mul, ":eix", LLM_FIXED_POINT_MULTIPLIER),
                (val_mul, ":eiy", LLM_FIXED_POINT_MULTIPLIER),
                (init_position, pos98),
                (position_set_x, pos98, ":eix"),
                (position_set_y, pos98, ":eiy"),
                (get_distance_between_positions_in_meters, ":e_inf_dist", pos97, pos98),
            (try_end),
            (val_max, ":e_inf_dist", 0),
            (val_min, ":e_inf_dist", LLM_DIST_MAX),
            # Distance to enemy cavalry centroid
            (assign, ":e_cav_dist", LLM_NO_ENEMY_DIST),
            (try_begin),
                (gt, ":e_cav_n", 0),
                (assign, ":ecx", ":e_cav_sum_x"),
                (val_div, ":ecx", ":e_cav_n"),
                (assign, ":ecy", ":e_cav_sum_y"),
                (val_div, ":ecy", ":e_cav_n"),
                (val_mul, ":ecx", LLM_FIXED_POINT_MULTIPLIER),
                (val_mul, ":ecy", LLM_FIXED_POINT_MULTIPLIER),
                (init_position, pos98),
                (position_set_x, pos98, ":ecx"),
                (position_set_y, pos98, ":ecy"),
                (get_distance_between_positions_in_meters, ":e_cav_dist", pos97, pos98),
            (try_end),
            (val_max, ":e_cav_dist", 0),
            (val_min, ":e_cav_dist", LLM_DIST_MAX),
            # Alive-ratio morale proxy [0..100]
            (try_begin),
                (le, "$g_llm_ai_initial_count", 0),
                (gt, ":ai_total", 0),
                (assign, "$g_llm_ai_initial_count", ":ai_total"),
            (try_end),
            (assign, ":morale", 75),
            (try_begin),
                (gt, "$g_llm_ai_initial_count", 0),
                (assign, ":morale", ":ai_total"),
                (val_mul, ":morale", 100),
                (val_div, ":morale", "$g_llm_ai_initial_count"),
            (try_end),
            (val_max, ":morale", 0),
            (val_min, ":morale", 100),
            # Clamp counts to match gateway BattleState schema bounds
            (val_min, ":inf_n", 1000),
            (val_min, ":cav_n", 1000),
            (val_min, ":skirm_n", 1000),
            (val_min, ":art_n", 100),
            (val_min, ":e_inf_n", 1000),
            (val_min, ":e_cav_n", 1000),
            (val_min, ":e_skirm_n", 1000),
            (val_min, ":e_art_n", 100),
            # Load into reg48..reg63 right before str_store_string (no intervening call_script)
            (assign, reg48, "$g_llm_last_seq"),
            (assign, reg49, ":inf_n"),
            (assign, reg50, ":cav_n"),
            (assign, reg51, ":skirm_n"),
            (assign, reg52, ":art_n"),
            (assign, reg53, ":e_inf_n"),
            (assign, reg54, ":e_cav_n"),
            (assign, reg55, ":e_skirm_n"),
            (assign, reg56, ":e_art_n"),
            (assign, reg57, ":e_inf_dist"),
            (assign, reg58, ":e_cav_dist"),
            (assign, reg59, ":morale"),
            (assign, reg60, ":ai_x"),
            (assign, reg61, ":ai_y"),
            (assign, reg62, ":enemy_x"),
            (assign, reg63, ":enemy_y"),
            (
                str_store_string,
                s63,
                "@"
                + LLM_GATEWAY_URL
                + "?seq={reg48}&inf_n={reg49}&cav_n={reg50}&skirm_n={reg51}&art_n={reg52}"
                + "&e_inf_n={reg53}&e_cav_n={reg54}&e_skirm_n={reg55}&e_art_n={reg56}"
                + "&e_inf_dist={reg57}&e_cav_dist={reg58}&morale={reg59}"
                + "&ai_x={reg60}&ai_y={reg61}&enemy_x={reg62}&enemy_y={reg63}&fmt=pipe",
            ),
            (send_message_to_url, s63, 0),
        ],
    ),
    # Consumes the protected high-register snapshot (reg96..reg110) saved by
    # game_receive_url_response and applies all 4 division orders safely.
    (
        "llm_dispatch_url_response",
        [
            # reg96 = version, reg97 = seq, reg98 = src
            # reg99..reg101  = d0 (Line Infantry: cmd, x, y)
            # reg102..reg104 = d1 (Cavalry: cmd, x, y)
            # reg105..reg107 = d2 (Skirmishers: cmd, x, y)
            # reg108..reg110 = d3 (Artillery: cmd, x, y)
            (assign, "$g_llm_applied_seq", reg97),
            (assign, "$g_llm_last_src", reg98),
            (
                call_script,
                "script_llm_apply_division_order",
                "$g_llm_ai_team",
                LLM_GRC_INFANTRY,
                reg99,
                reg100,
                reg101,
            ),
            (
                call_script,
                "script_llm_apply_division_order",
                "$g_llm_ai_team",
                LLM_GRC_CAVALRY,
                reg102,
                reg103,
                reg104,
            ),
            (
                call_script,
                "script_llm_apply_division_order",
                "$g_llm_ai_team",
                LLM_GRC_SKIRMISHERS,
                reg105,
                reg106,
                reg107,
            ),
            (
                call_script,
                "script_llm_apply_division_order",
                "$g_llm_ai_team",
                LLM_GRC_ARTILLERY,
                reg108,
                reg109,
                reg110,
            ),
        ],
    ),
    # Applies a single division order with explicit fixed-point meter->cm conversion
    # and terrain ground-level Z snap on high position register pos96.
    (
        "llm_apply_division_order",
        [
            (store_script_param, ":team", 1),
            (store_script_param, ":division", 2),
            (store_script_param, ":cmd", 3),
            (store_script_param, ":target_x", 4),
            (store_script_param, ":target_y", 5),
            (set_fixed_point_multiplier, LLM_FIXED_POINT_MULTIPLIER),
            (val_max, ":target_x", LLM_COORD_MIN),
            (val_min, ":target_x", LLM_COORD_MAX),
            (val_max, ":target_y", LLM_COORD_MIN),
            (val_min, ":target_y", LLM_COORD_MAX),
            (assign, ":fp_x", ":target_x"),
            (assign, ":fp_y", ":target_y"),
            (val_mul, ":fp_x", LLM_FIXED_POINT_MULTIPLIER),
            (val_mul, ":fp_y", LLM_FIXED_POINT_MULTIPLIER),
            (init_position, pos96),
            (position_set_x, pos96, ":fp_x"),
            (position_set_y, pos96, ":fp_y"),
            (position_set_z_to_ground_level, pos96),
            (try_begin),
                (eq, ":cmd", LLM_CMD_CHARGE),
                (team_give_order, ":team", ":division", mordr_charge),
            (else_try),
                (eq, ":cmd", LLM_CMD_ADVANCE),
                (team_set_order_position, ":team", ":division", pos96),
                (team_give_order, ":team", ":division", mordr_hold),
            (else_try),
                (eq, ":cmd", LLM_CMD_FALL_BACK),
                (team_set_order_position, ":team", ":division", pos96),
                (team_give_order, ":team", ":division", mordr_hold),
            (else_try),
                (eq, ":cmd", LLM_CMD_STAND_GROUND),
                (team_give_order, ":team", ":division", mordr_stand_ground),
            (else_try),
                (eq, ":cmd", LLM_CMD_FORM_SQUARE),
                (team_set_order_position, ":team", ":division", pos96),
                (team_give_order, ":team", ":division", mordr_hold),
                (team_give_order, ":team", ":division", mordr_stand_closer),
            (else_try),
                (eq, ":cmd", LLM_CMD_VOLLEY_LINE),
                (team_set_order_position, ":team", ":division", pos96),
                (team_give_order, ":team", ":division", mordr_hold),
                (team_give_order, ":team", ":division", mordr_fire_at_will),
            (else_try),
                (eq, ":cmd", LLM_CMD_SCREEN),
                (team_set_order_position, ":team", ":division", pos96),
                (team_give_order, ":team", ":division", mordr_hold),
                (team_give_order, ":team", ":division", mordr_spread_out),
            (else_try),
                (this_or_next | eq, ":cmd", LLM_CMD_FLANK_LEFT),
                (eq, ":cmd", LLM_CMD_FLANK_RIGHT),
                (team_set_order_position, ":team", ":division", pos96),
                (team_give_order, ":team", ":division", mordr_hold),
            (else_try),
                (eq, ":cmd", LLM_CMD_HOLD),
                (team_set_order_position, ":team", ":division", pos96),
                (team_give_order, ":team", ":division", mordr_hold),
            (try_end),
        ],
    ),
]


# ---------------------------------------------------------------------------
# Non-invasive W.R.E.C.K. preprocess_entities(glob) injection hooks
# ---------------------------------------------------------------------------
def _build_url_response_prefix(existing_body):
    """Wrap existing game_receive_url_response body with a high-register-protected router."""
    prefix = [
        (store_script_param, ":llm_num_integers", 1),
        (store_script_param, ":llm_num_strings", 2),
        (try_begin),
            # Strict protocol & error-sentinel guard (blocks { ! } ERROR!!! where num_integers=0, num_strings=1)
            (eq, ":llm_num_integers", LLM_PROTOCOL_FIELD_COUNT),
            (eq, ":llm_num_strings", 0),
            (eq, reg0, LLM_PROTOCOL_VERSION),
            (gt, reg1, "$g_llm_applied_seq"),
            (ge, reg2, 0),
            (le, reg2, 2),
            # Snapshot reg0..reg14 -> reg96..reg110 immediately before any call_script
            (assign, reg96, reg0),
            (assign, reg97, reg1),
            (assign, reg98, reg2),
            (assign, reg99, reg3),
            (assign, reg100, reg4),
            (assign, reg101, reg5),
            (assign, reg102, reg6),
            (assign, reg103, reg7),
            (assign, reg104, reg8),
            (assign, reg105, reg9),
            (assign, reg106, reg10),
            (assign, reg107, reg11),
            (assign, reg108, reg12),
            (assign, reg109, reg13),
            (assign, reg110, reg14),
            (call_script, "script_llm_dispatch_url_response"),
    ]
    if existing_body:
        return prefix + [(else_try,)] + list(existing_body) + [(try_end,)]
    return prefix + [(try_end,)]


def _build_qb_triggers():
    """Return the Quick Battle init and periodic tick triggers."""
    return [
        (
            ti_before_mission_start,
            0,
            0,
            [],
            [
                (assign, "$g_llm_commander_enabled", 1),
                (assign, "$g_llm_last_seq", 0),
                (assign, "$g_llm_applied_seq", 0),
                (assign, "$g_llm_ai_team", 1),
                (assign, "$g_llm_ai_team_detected", 0),
                (assign, "$g_llm_ai_initial_count", 0),
                (assign, "$g_llm_native_tactic_suppressed", 1),
            ],
        ),
        (
            LLM_TICK_INTERVAL_S,
            0,
            0,
            [
                (eq, "$g_llm_commander_enabled", 1),
            ],
            [
                (val_add, "$g_llm_last_seq", 1),
                (call_script, "script_llm_collect_and_request_tick"),
            ],
        ),
    ]


def _block_mentions_tactic_apply(block):
    for stmt in block:
        if not isinstance(stmt, (tuple, list)):
            continue
        for token in stmt:
            if "battle_tactic_apply" in str(token):
                return True
    return False


def _inject_url_response_router(glob):
    script_list = glob.get("scripts", [])
    for idx, entry in enumerate(script_list):
        if entry[0] == "game_receive_url_response":
            updated = (entry[0], _build_url_response_prefix(entry[1]))
            script_list[idx] = updated
            return
    script_list.append(("game_receive_url_response", _build_url_response_prefix([])))


def _inject_quick_battle_triggers(glob):
    mt_list = glob.get("mission_templates", [])
    guard_stmt = (neq, "$g_llm_native_tactic_suppressed", 1)
    for idx, mt in enumerate(mt_list):
        if mt[0] != "quick_battle_battle":
            continue
        triggers = list(mt[5])
        patched_triggers = []
        for trig in triggers:
            cond_block = list(trig[3])
            cons_block = trig[4]
            if _block_mentions_tactic_apply(cons_block) and guard_stmt not in cond_block:
                cond_block = [guard_stmt] + cond_block
            patched_triggers.append((trig[0], trig[1], trig[2], cond_block, cons_block))
        patched_triggers.extend(_build_qb_triggers())
        mt_list[idx] = (mt[0], mt[1], mt[2], mt[3], mt[4], patched_triggers)
        return


def preprocess_entities(glob):
    """W.R.E.C.K. hook executed after entity merge and before bytecode compilation."""
    _inject_url_response_router(glob)
    _inject_quick_battle_triggers(glob)
