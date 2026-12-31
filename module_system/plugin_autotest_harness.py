"""Compilable Python 3 W.R.E.C.K. AutoQA 365-day stress-test & 4-view studio harness plugin.

Drop this file alongside `module_info.py` (or in W.R.E.C.K.'s `system/` directory)
and add `import plugin_autotest_harness` at the bottom of `module_info.py`.

Protocol (Blueprint Section 4.1 & 6.2):
- Telemetry uplink via `send_message_to_url` (opcode 380, pure ASCII query params).
- Downlink pipe-delimited integers into `reg0..reg5`:
    `MAGIC_HEADER|CMD_ID|HAS_MORE_FLAG|arg0|arg1|arg2`
  where `MAGIC_HEADER = 900101`.
- Error sentinel filter: rejects `num_integers < 6` or `num_strings != 0` or `reg0 != 900101`
  (filters Warband's `{!} ERROR!!!` timeout response cleanly and coexists with
  `plugin_llm_commander.py` which uses `reg0 == 1`, 15 fields).
- High-register isolation: snapshots `reg0..reg5` -> `reg96..reg101` immediately before any
  `call_script` so mod logic never clobbers incoming IPC fields.
- Queue drain: whenever `HAS_MORE_FLAG (reg98) == 1`, immediately issues `GET /pull`
  via `send_message_to_url` after executing the current command.
- 4-view asset studio (`mt_autotest_studio`): orbits camera around Front (0), Side (1),
  Back (2), and CloseUp (3) on a clean flat studio scene for high-precision VLM inspection.
"""

from compiler import *  # noqa: F401, F403

register_plugin(__name__)

# ---------------------------------------------------------------------------
# AutoQA IPC Protocol Constants
# ---------------------------------------------------------------------------
AUTOQA_MAGIC_HEADER = 900101
AUTOQA_PROTOCOL_FIELD_COUNT = 6

AUTOQA_CONTROLLER_BASE_URL = "http://127.0.0.1:8090"
AUTOQA_HEARTBEAT_INTERVAL_H = 1.0
AUTOQA_MISSION_TIMEOUT_S = 90.0

# Command IDs (reg97)
AUTOQA_CMD_NOOP = 0
AUTOQA_CMD_REST_HOURS = 10          # arg0=hours, arg1=time_speed_multiplier, arg2=remain_attackable(0)
AUTOQA_CMD_PATROL_CENTER = 20       # arg0=target_party_id
AUTOQA_CMD_START_BATTLE = 30        # arg0=scene_id, arg1=enemy_troop_id
AUTOQA_CMD_START_DIALOG = 40        # arg0=troop_id
AUTOQA_CMD_PREPARE_QUICKSAVE = 50   # stop resting, ensure idle overworld, report ready_save=1
AUTOQA_CMD_FINISH_MISSION = 60      # force-exit current mission via finish_mission (opcode 1907)
AUTOQA_CMD_STUDIO_CAPTURE = 70      # arg0=view_index (0=front, 1=side, 2=back, 3=closeup)
AUTOQA_CMD_ENTER_STUDIO = 71        # arg0=studio_scene_id, arg1=subject_troop_id

# Harness state codes reported in telemetry
AUTOQA_STATE_OVERWORLD = 1
AUTOQA_STATE_MISSION = 2
AUTOQA_STATE_READY_SAVE = 3
AUTOQA_STATE_STUDIO = 4

# ---------------------------------------------------------------------------
# Top-level entities (must be declared at module level for W.R.E.C.K. IDs)
# ---------------------------------------------------------------------------
scripts = [
    # Send overworld/mission/studio telemetry heartbeat to local AutoQA HTTP controller.
    # Uses reg48..reg56 + s62 (within Native {reg0..63} string formatter bounds).
    (
        "autoqa_send_heartbeat",
        [
            (store_script_param, ":state_code", 1),
            (store_script_param, ":ready_save", 2),
            (store_current_day, ":cur_day"),
            (store_time_of_day, ":cur_hour"),
            (party_get_position, pos96, "p_main_party"),
            (set_fixed_point_multiplier, 100),
            (position_get_x, ":px", pos96),
            (position_get_y, ":py", pos96),
            (val_div, ":px", 100),
            (val_div, ":py", 100),
            (store_troop_gold, ":gold", "trp_player"),
            (store_troop_health, ":hp", "trp_player", 0),
            (assign, ":party_count", 0),
            (try_for_parties, ":p"),
                (party_is_active, ":p"),
                (val_add, ":party_count", 1),
            (try_end),
            (assign, reg48, ":cur_day"),
            (assign, reg49, ":cur_hour"),
            (assign, reg50, ":state_code"),
            (assign, reg51, ":px"),
            (assign, reg52, ":py"),
            (assign, reg53, ":party_count"),
            (assign, reg54, ":hp"),
            (assign, reg55, ":gold"),
            (assign, reg56, ":ready_save"),
            (
                str_store_string,
                s62,
                "@"
                + AUTOQA_CONTROLLER_BASE_URL
                + "/heartbeat?day={reg48}&hour={reg49}&state={reg50}"
                + "&x={reg51}&y={reg52}&parties={reg53}&hp={reg54}&gold={reg55}&ready_save={reg56}",
            ),
            (send_message_to_url, s62, 0),
        ],
    ),
    # Drain next queued command when HAS_MORE_FLAG == 1
    (
        "autoqa_pull_next_command",
        [
            (str_store_string, s62, "@" + AUTOQA_CONTROLLER_BASE_URL + "/pull"),
            (send_message_to_url, s62, 0),
        ],
    ),
    # Position studio camera around origin for Front(0), Side(1), Back(2), CloseUp(3)
    (
        "autoqa_set_studio_camera",
        [
            (store_script_param, ":view_idx", 1),
            (set_fixed_point_multiplier, 100),
            (mission_cam_set_mode, 1),
            (init_position, pos96),
            (try_begin),
                (eq, ":view_idx", 0),
                # Front view: 3.5m in front, eye height 1.5m
                (position_set_x, pos96, 0),
                (position_set_y, pos96, 350),
                (position_set_z, pos96, 150),
                (position_rotate_z, pos96, 180),
            (else_try),
                (eq, ":view_idx", 1),
                # Side view: 3.5m to the right
                (position_set_x, pos96, 350),
                (position_set_y, pos96, 0),
                (position_set_z, pos96, 150),
                (position_rotate_z, pos96, 90),
            (else_try),
                (eq, ":view_idx", 2),
                # Back view: 3.5m behind
                (position_set_x, pos96, 0),
                (position_set_y, pos96, -350),
                (position_set_z, pos96, 150),
            (else_try),
                # CloseUp view (view_idx == 3): 1.6m in front, helmet/chest height 1.65m
                (position_set_x, pos96, 0),
                (position_set_y, pos96, 160),
                (position_set_z, pos96, 165),
                (position_rotate_z, pos96, 180),
            (try_end),
            (mission_cam_set_position, pos96),
        ],
    ),
    # Execute a single command from protected high registers reg96..reg101
    (
        "autoqa_execute_command",
        [
            # reg96=MAGIC, reg97=CMD_ID, reg98=HAS_MORE_FLAG, reg99=arg0, reg100=arg1, reg101=arg2
            (assign, ":cmd_id", reg97),
            (assign, ":has_more", reg98),
            (assign, ":arg0", reg99),
            (assign, ":arg1", reg100),
            (assign, ":arg2", reg101),
            (try_begin),
                (eq, ":cmd_id", AUTOQA_CMD_REST_HOURS),
                (val_max, ":arg0", 1),
                (val_max, ":arg1", 1),
                (rest_for_hours, ":arg0", ":arg1", ":arg2"),
            (else_try),
                (eq, ":cmd_id", AUTOQA_CMD_PATROL_CENTER),
                (gt, ":arg0", 0),
                (party_is_active, ":arg0"),
                (party_relocate_near_party, "p_main_party", ":arg0", 1),
            (else_try),
                (eq, ":cmd_id", AUTOQA_CMD_START_BATTLE),
                (gt, ":arg0", 0),
                (set_jump_mission, "mt_lead_charge"),
                (set_visitor, 0, "trp_player"),
                (try_begin),
                    (gt, ":arg1", 0),
                    (set_visitor, 1, ":arg1"),
                (try_end),
                (jump_to_scene, ":arg0", 0),
                (change_screen_mission),
            (else_try),
                (eq, ":cmd_id", AUTOQA_CMD_START_DIALOG),
                (gt, ":arg0", 0),
                (start_map_conversation, ":arg0"),
            (else_try),
                (eq, ":cmd_id", AUTOQA_CMD_PREPARE_QUICKSAVE),
                (rest_for_hours, 0, 1, 0),
                (assign, "$g_autoqa_ready_quicksave", 1),
                (call_script, "script_autoqa_send_heartbeat", AUTOQA_STATE_READY_SAVE, 1),
                (assign, ":has_more", 0),
            (else_try),
                (eq, ":cmd_id", AUTOQA_CMD_FINISH_MISSION),
                (finish_mission, 0),
            (else_try),
                (eq, ":cmd_id", AUTOQA_CMD_STUDIO_CAPTURE),
                (call_script, "script_autoqa_set_studio_camera", ":arg0"),
                (call_script, "script_autoqa_send_heartbeat", AUTOQA_STATE_STUDIO, 0),
                (assign, ":has_more", 0),
            (else_try),
                (eq, ":cmd_id", AUTOQA_CMD_ENTER_STUDIO),
                (gt, ":arg0", 0),
                (set_jump_mission, "mt_autotest_studio"),
                (try_begin),
                    (gt, ":arg1", 0),
                    (set_visitor, 0, ":arg1"),
                (else_try),
                    (set_visitor, 0, "trp_player"),
                (try_end),
                (jump_to_scene, ":arg0", 0),
                (change_screen_mission),
            (try_end),
            # Queue drain: immediately pull next command if HAS_MORE_FLAG == 1
            (try_begin),
                (eq, ":has_more", 1),
                (call_script, "script_autoqa_pull_next_command"),
            (try_end),
        ],
    ),
]

simple_triggers = [
    (
        AUTOQA_HEARTBEAT_INTERVAL_H,
        [
            (neq, "$g_autoqa_disabled", 1),
            (call_script, "script_autoqa_send_heartbeat", AUTOQA_STATE_OVERWORLD, 0),
        ],
    ),
]

# Clean 4-view asset studio mission template (Section 6.2)
mission_templates = [
    (
        "autotest_studio",
        0,
        -1,
        "AutoQA Asset Studio",
        [
            (0, mtef_visitor_source, 0, aif_start_alarmed, 1, []),
        ],
        [
            (
                ti_after_mission_start,
                0,
                0,
                [],
                [
                    (call_script, "script_autoqa_set_studio_camera", 0),
                ],
            ),
            (
                1.0,
                0,
                0,
                [
                    (neq, "$g_autoqa_disabled", 1),
                ],
                [
                    (call_script, "script_autoqa_send_heartbeat", AUTOQA_STATE_STUDIO, 0),
                ],
            ),
        ],
    ),
]


# ---------------------------------------------------------------------------
# Non-invasive W.R.E.C.K. preprocess_entities(glob) injection
# ---------------------------------------------------------------------------
def _build_autoqa_url_prefix(existing_body):
    prefix = [
        (store_script_param, ":autoqa_num_ints", 1),
        (store_script_param, ":autoqa_num_strs", 2),
        (try_begin),
            (ge, ":autoqa_num_ints", AUTOQA_PROTOCOL_FIELD_COUNT),
            (eq, ":autoqa_num_strs", 0),
            (eq, reg0, AUTOQA_MAGIC_HEADER),
            (assign, reg96, reg0),
            (assign, reg97, reg1),
            (assign, reg98, reg2),
            (assign, reg99, reg3),
            (assign, reg100, reg4),
            (assign, reg101, reg5),
            (call_script, "script_autoqa_execute_command"),
    ]
    if existing_body:
        return prefix + [(else_try,)] + list(existing_body) + [(try_end,)]
    return prefix + [(try_end,)]


def _build_mission_watchdog_triggers():
    """Inject mission heartbeat and 90s anti-hang timeout into battle/scene templates."""
    return [
        (
            ti_before_mission_start,
            0,
            0,
            [],
            [
                (assign, "$g_autoqa_mission_elapsed", 0),
            ],
        ),
        (
            5.0,
            0,
            0,
            [
                (neq, "$g_autoqa_disabled", 1),
            ],
            [
                (val_add, "$g_autoqa_mission_elapsed", 5),
                (call_script, "script_autoqa_send_heartbeat", AUTOQA_STATE_MISSION, 0),
                (try_begin),
                    (ge, "$g_autoqa_mission_elapsed", int(AUTOQA_MISSION_TIMEOUT_S)),
                    (finish_mission, 0),
                (try_end),
            ],
        ),
    ]


def _inject_url_router(glob):
    script_list = glob.get("scripts", [])
    for idx, entry in enumerate(script_list):
        if entry[0] == "game_receive_url_response":
            script_list[idx] = (entry[0], _build_autoqa_url_prefix(entry[1]))
            return
    script_list.append(("game_receive_url_response", _build_autoqa_url_prefix([])))


def _inject_mission_watchdogs(glob):
    mt_list = glob.get("mission_templates", [])
    injected = _build_mission_watchdog_triggers()
    for idx, mt in enumerate(mt_list):
        if mt[0] in ("autotest_studio", "mt_autotest_studio"):
            continue
        triggers = list(mt[5])
        triggers.extend(injected)
        mt_list[idx] = (mt[0], mt[1], mt[2], mt[3], mt[4], triggers)


def preprocess_entities(glob):
    """W.R.E.C.K. hook: wire AutoQA IPC router and mission heartbeat/timeout watchdogs."""
    _inject_url_router(glob)
    _inject_mission_watchdogs(glob)
