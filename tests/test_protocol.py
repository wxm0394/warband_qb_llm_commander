"""Tests for 15-field wire protocol encoding/decoding."""

import json

import pytest

from gateway.models import CommanderDecision, DecisionSource, DivisionOrder, OrderCode
from gateway.protocol import (
    PROTOCOL_FIELD_COUNT,
    PROTOCOL_VERSION,
    decode_pipe,
    decision_to_ints,
    encode_decision,
)


def _sample_decision() -> CommanderDecision:
    return CommanderDecision(
        seq=7,
        source=DecisionSource.LLM_LIVE,
        d0=DivisionOrder(cmd=OrderCode.VOLLEY_LINE, x=10, y=20),
        d1=DivisionOrder(cmd=OrderCode.FLANK_RIGHT, x=45, y=110),
        d2=DivisionOrder(cmd=OrderCode.SCREEN, x=10, y=40),
        d3=DivisionOrder(cmd=OrderCode.HOLD, x=10, y=-25),
        rationale="Hold ridge line and screen front.",
    )


def test_pipe_roundtrip_15_fields() -> None:
    decision = _sample_decision()
    line = encode_decision(decision, fmt="pipe")
    parts = line.split("|")
    assert len(parts) == PROTOCOL_FIELD_COUNT
    assert [int(p) for p in parts] == decision_to_ints(decision)
    assert int(parts[0]) == PROTOCOL_VERSION
    assert int(parts[1]) == 7
    assert int(parts[2]) == DecisionSource.LLM_LIVE

    decoded = decode_pipe(line)
    assert decoded.seq == decision.seq
    assert decoded.source == decision.source
    assert decoded.d0 == decision.d0
    assert decoded.d1 == decision.d1
    assert decoded.d2 == decision.d2
    assert decoded.d3 == decision.d3


def test_csv_format_has_15_integers() -> None:
    decision = _sample_decision()
    csv_line = encode_decision(decision, fmt="csv")
    nums = [int(p) for p in csv_line.split(",")]
    assert len(nums) == 15
    assert nums == decision_to_ints(decision)


def test_json_format_contains_named_divisions_and_reg_vector() -> None:
    decision = _sample_decision()
    payload = json.loads(encode_decision(decision, fmt="json"))
    assert payload["version"] == PROTOCOL_VERSION
    assert payload["seq"] == 7
    assert payload["source_name"] == "LLM_LIVE"
    assert payload["divisions"]["d0_line_infantry"]["cmd_name"] == "VOLLEY_LINE"
    assert len(payload["reg_vector"]) == 15


def test_decode_pipe_rejects_wrong_field_count() -> None:
    with pytest.raises(ValueError, match="Expected 15 fields"):
        decode_pipe("1|2|3|4")


def test_decode_pipe_rejects_wrong_version() -> None:
    with pytest.raises(ValueError, match="Unsupported protocol version"):
        decode_pipe("99|1|0|0|0|0|0|0|0|0|0|0|0|0|0")
