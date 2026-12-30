"""15-field wire protocol encoding/decoding for Warband reg0..reg14."""

from __future__ import annotations

import json
from typing import Literal

from .models import CommanderDecision, DecisionSource, DivisionOrder, OrderCode

PROTOCOL_VERSION = 1
PROTOCOL_FIELD_COUNT = 15

FormatType = Literal["pipe", "csv", "json"]


def decision_to_ints(decision: CommanderDecision) -> list[int]:
    """Return the 15 integer fields mapping directly to reg0..reg14."""
    fields = [
        PROTOCOL_VERSION,
        int(decision.seq),
        int(decision.source),
    ]
    for div in decision.as_divisions():
        fields.extend([int(div.cmd), int(div.x), int(div.y)])
    return fields


def encode_pipe(decision: CommanderDecision) -> str:
    return "|".join(str(v) for v in decision_to_ints(decision))


def encode_csv(decision: CommanderDecision) -> str:
    return ",".join(str(v) for v in decision_to_ints(decision))


def encode_json(decision: CommanderDecision) -> str:
    payload = {
        "version": PROTOCOL_VERSION,
        "seq": int(decision.seq),
        "source": int(decision.source),
        "source_name": decision.source.name,
        "divisions": {
            "d0_line_infantry": {"cmd": int(decision.d0.cmd), "cmd_name": decision.d0.cmd.name, "x": decision.d0.x, "y": decision.d0.y},
            "d1_cavalry": {"cmd": int(decision.d1.cmd), "cmd_name": decision.d1.cmd.name, "x": decision.d1.x, "y": decision.d1.y},
            "d2_skirmishers": {"cmd": int(decision.d2.cmd), "cmd_name": decision.d2.cmd.name, "x": decision.d2.x, "y": decision.d2.y},
            "d3_artillery": {"cmd": int(decision.d3.cmd), "cmd_name": decision.d3.cmd.name, "x": decision.d3.x, "y": decision.d3.y},
        },
        "rationale": decision.rationale,
        "reg_vector": decision_to_ints(decision),
    }
    return json.dumps(payload, separators=(",", ":"))


def encode_decision(decision: CommanderDecision, fmt: FormatType = "pipe") -> str:
    if fmt == "pipe":
        return encode_pipe(decision)
    if fmt == "csv":
        return encode_csv(decision)
    if fmt == "json":
        return encode_json(decision)
    raise ValueError(f"Unsupported format: {fmt!r}")


def decode_pipe(line: str) -> CommanderDecision:
    """Parse a 15-field '|'-delimited integer response back into CommanderDecision."""
    parts = line.strip().split("|")
    if len(parts) != PROTOCOL_FIELD_COUNT:
        raise ValueError(f"Expected {PROTOCOL_FIELD_COUNT} fields, got {len(parts)}: {line!r}")
    nums = [int(p) for p in parts]
    version, seq, source = nums[0], nums[1], nums[2]
    if version != PROTOCOL_VERSION:
        raise ValueError(f"Unsupported protocol version: {version}")
    return CommanderDecision(
        seq=seq,
        source=DecisionSource(source),
        d0=DivisionOrder(cmd=OrderCode(nums[3]), x=nums[4], y=nums[5]),
        d1=DivisionOrder(cmd=OrderCode(nums[6]), x=nums[7], y=nums[8]),
        d2=DivisionOrder(cmd=OrderCode(nums[9]), x=nums[10], y=nums[11]),
        d3=DivisionOrder(cmd=OrderCode(nums[12]), x=nums[13], y=nums[14]),
    )
