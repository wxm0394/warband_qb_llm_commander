"""Deterministic 1815 Napoleonic rule-based fallback commander."""

from __future__ import annotations

from .models import BattleState, CommanderDecision, DecisionSource, DivisionOrder, OrderCode


def _clamp(value: int, low: int = -500, high: int = 500) -> int:
    return max(low, min(high, value))


def decide_fallback(state: BattleState) -> CommanderDecision:
    """Compute safe, deterministic 1815 line-tactics orders for all 4 divisions."""
    dx = state.enemy_x - state.ai_x
    dy = state.enemy_y - state.ai_y
    step_x = 0 if dx == 0 else (15 if dx > 0 else -15)
    step_y = 0 if dy == 0 else (15 if dy > 0 else -15)

    # Division 0: Line infantry
    if state.e_cav_n > 0 and state.e_cav_dist <= 35:
        d0 = DivisionOrder(cmd=OrderCode.FORM_SQUARE, x=state.ai_x, y=state.ai_y)
        inf_note = "anti-cavalry square"
    elif state.e_inf_dist <= 120:
        d0 = DivisionOrder(cmd=OrderCode.VOLLEY_LINE, x=state.ai_x, y=state.ai_y)
        inf_note = "musket volley line"
    else:
        d0 = DivisionOrder(
            cmd=OrderCode.ADVANCE,
            x=_clamp(state.ai_x + step_x),
            y=_clamp(state.ai_y + step_y),
        )
        inf_note = "advance in line"

    # Division 1: Cavalry
    if state.cav_n == 0:
        d1 = DivisionOrder(cmd=OrderCode.HOLD, x=state.ai_x, y=state.ai_y)
    elif state.e_cav_n > 0 and state.e_cav_dist <= 45:
        d1 = DivisionOrder(cmd=OrderCode.CHARGE, x=state.enemy_x, y=state.enemy_y)
    elif state.e_inf_dist <= 90 and state.morale >= 50:
        d1 = DivisionOrder(
            cmd=OrderCode.FLANK_RIGHT,
            x=_clamp(state.enemy_x + 30),
            y=state.enemy_y,
        )
    else:
        d1 = DivisionOrder(
            cmd=OrderCode.FLANK_LEFT,
            x=_clamp(state.ai_x - 35),
            y=_clamp(state.ai_y + (step_y // 2)),
        )

    # Division 2: Skirmishers (screen ahead of line)
    if state.skirm_n == 0 or (state.e_cav_n > 0 and state.e_cav_dist <= 35):
        retreat_y = _clamp(state.ai_y - 10 if dy >= 0 else state.ai_y + 10)
        d2 = DivisionOrder(cmd=OrderCode.FALL_BACK, x=state.ai_x, y=retreat_y)
    else:
        screen_y = _clamp(state.ai_y + (20 if dy >= 0 else -20))
        d2 = DivisionOrder(cmd=OrderCode.SCREEN, x=state.ai_x, y=screen_y)

    # Division 3: Artillery (rear battery position)
    rear_y = _clamp(state.ai_y - 25 if dy >= 0 else state.ai_y + 25)
    d3 = DivisionOrder(cmd=OrderCode.HOLD, x=state.ai_x, y=rear_y)

    return CommanderDecision(
        seq=state.seq,
        source=DecisionSource.FALLBACK,
        d0=d0,
        d1=d1,
        d2=d2,
        d3=d3,
        rationale=f"1815 fallback: {inf_note}, skirmisher screen, rear artillery.",
    )
