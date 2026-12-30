"""Tests verifying plugin_llm_commander.py against a mock W.R.E.C.K. compiler."""

from __future__ import annotations

import importlib.util
import re
import sys
import types
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import GatewayConfig

PLUGIN_PATH = Path(__file__).resolve().parent.parent / "module_system" / "plugin_llm_commander.py"


class _Sym:
    """Symbolic stand-in for W.R.E.C.K. opcodes, registers, and constants."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __or__(self, other: object) -> "_Sym":
        return _Sym(f"{self.name}|{other}")

    def __ror__(self, other: object) -> "_Sym":
        return _Sym(f"{other}|{self.name}")

    def __repr__(self) -> str:
        return self.name

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Sym) and self.name == other.name

    def __hash__(self) -> int:
        return hash(self.name)


def _load_plugin_with_mock_wreck():
    registered: list[str] = []
    compiler_mod = types.ModuleType("compiler")

    def register_plugin(name: str) -> None:
        registered.append(name)

    compiler_mod.register_plugin = register_plugin  # type: ignore[attr-defined]

    opcodes_and_consts = [
        "set_fixed_point_multiplier",
        "assign",
        "val_add",
        "val_mul",
        "val_div",
        "val_max",
        "val_min",
        "eq",
        "neq",
        "gt",
        "ge",
        "lt",
        "le",
        "this_or_next",
        "try_begin",
        "else_try",
        "try_end",
        "try_for_agents",
        "agent_is_alive",
        "agent_is_human",
        "agent_get_team",
        "agent_get_division",
        "agent_get_position",
        "init_position",
        "position_get_x",
        "position_get_y",
        "position_set_x",
        "position_set_y",
        "position_set_z_to_ground_level",
        "get_distance_between_positions_in_meters",
        "str_store_string",
        "send_message_to_url",
        "store_script_param",
        "call_script",
        "team_give_order",
        "team_set_order_position",
        "mordr_hold",
        "mordr_advance",
        "mordr_fall_back",
        "mordr_charge",
        "mordr_stand_ground",
        "mordr_stand_closer",
        "mordr_spread_out",
        "mordr_fire_at_will",
        "grc_infantry",
        "grc_archers",
        "grc_cavalry",
        "ti_before_mission_start",
    ]
    for name in opcodes_and_consts:
        setattr(compiler_mod, name, _Sym(name))

    for i in range(128):
        setattr(compiler_mod, f"reg{i}", _Sym(f"reg{i}"))
        setattr(compiler_mod, f"s{i}", _Sym(f"s{i}"))
        setattr(compiler_mod, f"pos{i}", _Sym(f"pos{i}"))

    prev = sys.modules.get("compiler")
    sys.modules["compiler"] = compiler_mod
    try:
        spec = importlib.util.spec_from_file_location("plugin_llm_commander", PLUGIN_PATH)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, registered, compiler_mod
    finally:
        if prev is None:
            sys.modules.pop("compiler", None)
        else:
            sys.modules["compiler"] = prev


def test_plugin_registers_and_declares_core_scripts() -> None:
    plugin, registered, _ = _load_plugin_with_mock_wreck()
    assert registered == ["plugin_llm_commander"]
    script_names = [name for name, _ in plugin.scripts]
    assert script_names == [
        "llm_collect_and_request_tick",
        "llm_dispatch_url_response",
        "llm_apply_division_order",
    ]


def test_preprocess_wraps_existing_url_response_and_protects_high_registers() -> None:
    plugin, _, compiler = _load_plugin_with_mock_wreck()
    orig_body = [(compiler.assign, "$g_other_mod_ran", 1)]
    glob = {
        "scripts": [("game_receive_url_response", orig_body)],
        "mission_templates": [],
    }

    plugin.preprocess_entities(glob)
    _, body = glob["scripts"][0]

    # Must snapshot reg0..reg14 -> reg96..reg110 BEFORE calling script_llm_dispatch_url_response
    dispatch_idx = body.index((compiler.call_script, "script_llm_dispatch_url_response"))
    for i in range(15):
        snap_stmt = (compiler.assign, getattr(compiler, f"reg{96 + i}"), getattr(compiler, f"reg{i}"))
        assert snap_stmt in body[:dispatch_idx]

    # Original mod logic must remain intact inside else_try fallback
    else_idx = body.index((compiler.else_try))
    assert orig_body[0] in body[else_idx:]


def test_preprocess_creates_url_response_when_absent_and_gates_quick_battle() -> None:
    plugin, _, compiler = _load_plugin_with_mock_wreck()
    native_tactic_trigger = (
        5.0,
        0,
        0,
        [(compiler.eq, "$g_battle_result", 0)],
        [(compiler.call_script, "script_battle_tactic_apply")],
    )
    glob = {
        "scripts": [],
        "mission_templates": [
            ("quick_battle_battle", 0, -1, "QB", [], [native_tactic_trigger]),
        ],
    }

    plugin.preprocess_entities(glob)

    assert len(glob["scripts"]) == 1
    assert glob["scripts"][0][0] == "game_receive_url_response"

    triggers = glob["mission_templates"][0][5]
    # Native battle_tactic_apply trigger is gated first, plus 2 injected triggers
    assert len(triggers) == 3
    assert triggers[0][3][0] == (compiler.neq, "$g_llm_native_tactic_suppressed", 1)
    assert triggers[1][0] == compiler.ti_before_mission_start
    assert triggers[2][0] == plugin.LLM_TICK_INTERVAL_S


def test_fixed_point_conversion_and_ground_snap_in_apply_division_order() -> None:
    plugin, _, compiler = _load_plugin_with_mock_wreck()
    script_map = dict(plugin.scripts)
    body = script_map["llm_apply_division_order"]

    assert (compiler.set_fixed_point_multiplier, 100) in body
    assert (compiler.val_mul, ":fp_x", 100) in body
    assert (compiler.val_mul, ":fp_y", 100) in body
    assert (compiler.position_set_z_to_ground_level, compiler.pos96) in body


def test_telemetry_url_template_matches_gateway_tick_endpoint() -> None:
    plugin, _, compiler = _load_plugin_with_mock_wreck()
    script_map = dict(plugin.scripts)
    body = script_map["llm_collect_and_request_tick"]

    # Extract URL template string from str_store_string
    url_templates = [
        stmt[2]
        for stmt in body
        if isinstance(stmt, tuple) and stmt[0] == compiler.str_store_string
    ]
    assert len(url_templates) == 1
    raw_url = url_templates[0].lstrip("@")

    # Replace {reg48..63} with realistic integer samples and call live FastAPI /wb/tick
    sample_url = re.sub(r"\{reg\d+\}", "12", raw_url)
    parsed = urlparse(sample_url)
    params = parse_qs(parsed.query)
    expected_keys = {
        "seq",
        "inf_n",
        "cav_n",
        "skirm_n",
        "art_n",
        "e_inf_n",
        "e_cav_n",
        "e_skirm_n",
        "e_art_n",
        "e_inf_dist",
        "e_cav_dist",
        "morale",
        "ai_x",
        "ai_y",
        "enemy_x",
        "enemy_y",
        "fmt",
    }
    assert set(params.keys()) == expected_keys

    app = create_app(config=GatewayConfig(llm_api_key=""))
    client = TestClient(app)
    resp = client.get(f"{parsed.path}?{parsed.query}")
    assert resp.status_code == 200
    assert len(resp.text.strip().split("|")) == 15
