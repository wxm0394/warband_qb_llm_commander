"""1815 Napoleonic line-tactics prompt compiler and strict fenced-JSON parser."""

from __future__ import annotations

import json
import re
from typing import Any

from .models import BattleState, CommanderDecision, DecisionSource, DivisionOrder, OrderCode

SYSTEM_PROMPT = (
    "You are an 1815 Napoleonic battlefield commander controlling four Warband Quick Battle divisions: "
    "d0 (Line Infantry), d1 (Cavalry), d2 (Skirmishers), and d3 (Artillery). "
    "Respond ONLY with a JSON object (optionally inside ```json fences) with keys "
    "d0, d1, d2, d3 and optional rationale. Each division object must contain "
    "cmd (one of HOLD, ADVANCE, FALL_BACK, CHARGE, STAND_GROUND, VOLLEY_LINE, "
    "FORM_SQUARE, SCREEN, FLANK_LEFT, FLANK_RIGHT) and integer coordinates x, y in [-500, 500]. "
    "Prioritize FORM_SQUARE for line infantry against near cavalry, VOLLEY_LINE inside musket range, "
    "skirmisher screening ahead of the main line, and keeping artillery safely to the rear."
)

_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def compile_messages(state: BattleState) -> list[dict[str, str]]:
    allowed = ", ".join(member.name for member in OrderCode)
    user_content = (
        f"Tick seq={state.seq} terrain={state.terrain}\n"
        f"Own forces: inf={state.inf_n}, cav={state.cav_n}, skirm={state.skirm_n}, art={state.art_n}, morale={state.morale}\n"
        f"Enemy forces: inf={state.e_inf_n}, cav={state.e_cav_n}, skirm={state.e_skirm_n}, art={state.e_art_n}\n"
        f"Ranges: e_inf_dist={state.e_inf_dist}m, e_cav_dist={state.e_cav_dist}m\n"
        f"Positions: ai=({state.ai_x},{state.ai_y}), enemy=({state.enemy_x},{state.enemy_y})\n"
        f"Allowed commands: {allowed}\n"
        "Return strict JSON now."
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def _extract_json_text(raw: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE)
    match = _FENCE_RE.search(cleaned)
    if match:
        return match.group(1)
    decoder = json.JSONDecoder()
    idx = 0
    while True:
        start = cleaned.find("{", idx)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(cleaned, start)
            if isinstance(obj, dict):
                return cleaned[start:end]
        except json.JSONDecodeError:
            pass
        idx = start + 1
    raise ValueError("No JSON object found in LLM response")


def parse_llm_decision(raw: str, seq: int) -> CommanderDecision:
    """Extract and validate a fenced or bare JSON decision from LLM output."""
    text = _extract_json_text(raw)
    data: Any = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("LLM JSON root must be an object")

    for key in ("d0", "d1", "d2", "d3"):
        if key not in data or not isinstance(data[key], dict):
            raise ValueError(f"Missing or invalid division object: {key}")

    return CommanderDecision(
        seq=seq,
        source=DecisionSource.LLM_LIVE,
        d0=DivisionOrder(**data["d0"]),
        d1=DivisionOrder(**data["d1"]),
        d2=DivisionOrder(**data["d2"]),
        d3=DivisionOrder(**data["d3"]),
        rationale=str(data.get("rationale", ""))[:240],
    )
