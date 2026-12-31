"""Core data models and wire enums for Warband Quick Battle LLM Commander."""

from __future__ import annotations

from enum import IntEnum

from pydantic import BaseModel, Field, field_validator


class OrderCode(IntEnum):
    HOLD = 0
    ADVANCE = 1
    FALL_BACK = 2
    CHARGE = 3
    STAND_GROUND = 4
    VOLLEY_LINE = 5
    FORM_SQUARE = 6
    SCREEN = 7
    FLANK_LEFT = 8
    FLANK_RIGHT = 9


class DecisionSource(IntEnum):
    FALLBACK = 0
    LLM_LIVE = 1
    LLM_CACHED = 2


ORDER_NAME_MAP: dict[str, OrderCode] = {member.name: member for member in OrderCode}


def parse_order_code(value: int | str) -> OrderCode:
    if isinstance(value, bool):
        raise ValueError(f"Boolean is not a valid order code: {value!r}")
    if isinstance(value, OrderCode):
        return value
    if isinstance(value, int):
        return OrderCode(value)
    text = str(value).strip().upper()
    if text.isdigit():
        return OrderCode(int(text))
    if text in ORDER_NAME_MAP:
        return ORDER_NAME_MAP[text]
    raise ValueError(f"Unknown order code: {value!r}")


class DivisionOrder(BaseModel):
    cmd: OrderCode
    x: int = Field(ge=-500, le=500)
    y: int = Field(ge=-500, le=500)

    @field_validator("cmd", mode="before")
    @classmethod
    def _coerce_cmd(cls, value: object) -> OrderCode:
        if isinstance(value, (int, str, OrderCode)):
            return parse_order_code(value)
        raise ValueError(f"Invalid cmd type: {type(value).__name__}")


class CommanderDecision(BaseModel):
    seq: int = Field(ge=0)
    source: DecisionSource = DecisionSource.FALLBACK
    d0: DivisionOrder  # Line infantry
    d1: DivisionOrder  # Cavalry
    d2: DivisionOrder  # Skirmishers
    d3: DivisionOrder  # Artillery
    rationale: str = ""

    def as_divisions(self) -> tuple[DivisionOrder, DivisionOrder, DivisionOrder, DivisionOrder]:
        return (self.d0, self.d1, self.d2, self.d3)


class BattleState(BaseModel):
    seq: int = Field(ge=0)
    inf_n: int = Field(default=60, ge=0, le=1000)
    cav_n: int = Field(default=16, ge=0, le=1000)
    skirm_n: int = Field(default=20, ge=0, le=1000)
    art_n: int = Field(default=6, ge=0, le=100)
    e_inf_n: int = Field(default=60, ge=0, le=1000)
    e_cav_n: int = Field(default=16, ge=0, le=1000)
    e_skirm_n: int = Field(default=20, ge=0, le=1000)
    e_art_n: int = Field(default=6, ge=0, le=100)
    e_inf_dist: int = Field(default=150, ge=0, le=1000)
    e_cav_dist: int = Field(default=180, ge=0, le=1000)
    morale: int = Field(default=75, ge=0, le=100)
    ai_x: int = Field(default=0, ge=-500, le=500)
    ai_y: int = Field(default=0, ge=-500, le=500)
    enemy_x: int = Field(default=0, ge=-500, le=500)
    enemy_y: int = Field(default=150, ge=-500, le=500)
    terrain: str = Field(default="open_field", max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
