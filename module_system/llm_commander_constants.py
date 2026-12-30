"""Constants for zero-WSE2 Native Linux Warband Quick Battle LLM Commander."""

# Keep 0 for pure Native Linux Warband 1.171/1.174 compatibility.
LLM_ENABLE_WSE2_HOOKS = 0

LLM_PROTOCOL_VERSION = 1
LLM_PROTOCOL_FIELD_COUNT = 15

# Local HTTP gateway endpoint (never pass API keys into Warband UI overlays).
LLM_GATEWAY_URL = "http://127.0.0.1:8080/wb/tick"
LLM_TICK_INTERVAL_S = 2.0

# Fixed-point scale used by position_get_x/y and position_set_x/y (100 = cm, 1m = 100 units).
LLM_FIXED_POINT_MULTIPLIER = 100
LLM_COORD_MIN = -500
LLM_COORD_MAX = 500
LLM_DIST_MAX = 1000

# Decision source values (reg2)
LLM_SRC_FALLBACK = 0
LLM_SRC_LIVE = 1
LLM_SRC_CACHED = 2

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

# Protocol division slot indices (d0..d3)
LLM_DIV_INFANTRY = 0
LLM_DIV_CAVALRY = 1
LLM_DIV_SKIRMISHERS = 2
LLM_DIV_ARTILLERY = 3

# Native Warband grc_* mapping (grc_infantry=0, grc_archers=1, grc_cavalry=2, custom=3)
LLM_NATIVE_GRC_INFANTRY = 0
LLM_NATIVE_GRC_SKIRMISHERS = 1
LLM_NATIVE_GRC_CAVALRY = 2
LLM_NATIVE_GRC_ARTILLERY = 3

# Global variable names (adjust if colliding with existing mod globals)
LLM_GLOBAL_ENABLED = "$g_llm_commander_enabled"
LLM_GLOBAL_SEQ = "$g_llm_last_seq"
LLM_GLOBAL_APPLIED_SEQ = "$g_llm_applied_seq"
LLM_GLOBAL_AI_TEAM = "$g_llm_ai_team"
LLM_GLOBAL_AI_INITIAL_COUNT = "$g_llm_ai_initial_count"
LLM_GLOBAL_LAST_SRC = "$g_llm_last_src"
LLM_GLOBAL_NATIVE_SUPPRESSED = "$g_llm_native_tactic_suppressed"
