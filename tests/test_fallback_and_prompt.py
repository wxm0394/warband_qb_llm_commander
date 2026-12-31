"""Tests for deterministic 1815 fallback commander and prompt compiler/parser."""

import pytest

from gateway.fallback_commander import decide_fallback
from gateway.models import BattleState, DecisionSource, OrderCode
from gateway.prompt_compiler import compile_messages, parse_llm_decision


def test_fallback_forms_square_against_near_cavalry() -> None:
    state = BattleState(seq=3, e_cav_n=20, e_cav_dist=25, e_inf_dist=100, ai_x=0, ai_y=0)
    decision = decide_fallback(state)
    assert decision.source == DecisionSource.FALLBACK
    assert decision.d0.cmd == OrderCode.FORM_SQUARE
    assert decision.d2.cmd == OrderCode.FALL_BACK
    assert decision.d3.y < state.ai_y


def test_fallback_volley_line_in_musket_range() -> None:
    state = BattleState(seq=4, e_cav_n=10, e_cav_dist=150, e_inf_dist=95, ai_x=5, ai_y=10, enemy_y=105)
    decision = decide_fallback(state)
    assert decision.d0.cmd == OrderCode.VOLLEY_LINE
    assert decision.d2.cmd == OrderCode.SCREEN
    assert decision.d2.y > state.ai_y
    assert decision.d3.cmd == OrderCode.HOLD
    assert decision.d3.y < state.ai_y


def test_fallback_advances_when_far_from_enemy() -> None:
    state = BattleState(seq=5, e_cav_dist=220, e_inf_dist=240, ai_x=0, ai_y=0, enemy_x=20, enemy_y=240)
    decision = decide_fallback(state)
    assert decision.d0.cmd == OrderCode.ADVANCE
    assert decision.d0.y > state.ai_y


def test_compile_messages_includes_1815_doctrine_and_state() -> None:
    state = BattleState(seq=11, inf_n=80, cav_n=24, terrain="gentle_hill", e_cav_dist=32)
    msgs = compile_messages(state)
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system"
    assert "FORM_SQUARE" in msgs[0]["content"]
    assert "VOLLEY_LINE" in msgs[0]["content"]
    assert "seq=11" in msgs[1]["content"]
    assert "gentle_hill" in msgs[1]["content"]


def test_parse_llm_decision_accepts_fenced_json() -> None:
    raw = """Here is the tactical order:
```json
{
  "d0": {"cmd": "FORM_SQUARE", "x": 0, "y": 5},
  "d1": {"cmd": "CHARGE", "x": 30, "y": 60},
  "d2": {"cmd": "SCREEN", "x": 0, "y": 25},
  "d3": {"cmd": "HOLD", "x": 0, "y": -20},
  "rationale": "Counter enemy cavalry charge."
}
```"""
    decision = parse_llm_decision(raw, seq=42)
    assert decision.seq == 42
    assert decision.source == DecisionSource.LLM_LIVE
    assert decision.d0.cmd == OrderCode.FORM_SQUARE
    assert decision.d1.cmd == OrderCode.CHARGE
    assert decision.d2.cmd == OrderCode.SCREEN
    assert decision.d3.cmd == OrderCode.HOLD


def test_parse_llm_decision_rejects_invalid_output() -> None:
    with pytest.raises(ValueError):
        parse_llm_decision("no json here", seq=1)

    with pytest.raises(ValueError, match="Missing or invalid division object"):
        parse_llm_decision('{"d0": {"cmd": "HOLD", "x": 0, "y": 0}}', seq=1)


def test_fallback_skirmishers_retreat_north_when_enemy_is_south() -> None:
    state = BattleState(
        seq=6,
        e_cav_n=20,
        e_cav_dist=25,
        ai_x=0,
        ai_y=100,
        enemy_x=0,
        enemy_y=20,
    )
    decision = decide_fallback(state)
    assert decision.d2.cmd == OrderCode.FALL_BACK
    assert decision.d2.y == 110


def test_parse_llm_decision_strips_think_block_and_finds_json() -> None:
    raw = (
        '<think>{"bad": 1} considering cavalry threat</think> '
        '{"d0": {"cmd": "FORM_SQUARE", "x": 0, "y": 0}, '
        '"d1": {"cmd": "CHARGE", "x": 10, "y": 20}, '
        '"d2": {"cmd": "SCREEN", "x": 0, "y": 15}, '
        '"d3": {"cmd": "HOLD", "x": 0, "y": -20}}'
    )
    decision = parse_llm_decision(raw, seq=7)
    assert decision.seq == 7
    assert decision.source == DecisionSource.LLM_LIVE
    assert decision.d0.cmd == OrderCode.FORM_SQUARE
    assert decision.d1.cmd == OrderCode.CHARGE
