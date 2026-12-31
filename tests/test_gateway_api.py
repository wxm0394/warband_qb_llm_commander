"""Integration tests for FastAPI gateway endpoints."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway.app import create_app
from gateway.config import GatewayConfig
from gateway.llm_client import OpenAICompatibleClient
from gateway.models import BattleState, DecisionSource, DivisionOrder, OrderCode, parse_order_code
from gateway.protocol import decode_pipe


def test_health_and_masked_config() -> None:
    cfg = GatewayConfig(
        llm_api_key="sk-secret1234567890abcd",
        llm_model="gpt-4o-mini",
        enable_llm=True,
    )
    app = create_app(config=cfg, llm_client=None)
    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    conf = client.get("/config")
    assert conf.status_code == 200
    body = conf.json()
    assert body["llm_api_key"] == "sk-s...abcd"
    assert "secret1234567890" not in json.dumps(body)


def test_wb_tick_pipe_csv_json_formats() -> None:
    app = create_app(config=GatewayConfig(enable_llm=False))
    client = TestClient(app)

    r_pipe = client.get("/wb/tick?seq=10&e_cav_n=15&e_cav_dist=25&fmt=pipe")
    assert r_pipe.status_code == 200
    decoded = decode_pipe(r_pipe.text)
    assert decoded.seq == 10
    assert decoded.source == DecisionSource.FALLBACK
    assert decoded.d0.cmd == OrderCode.FORM_SQUARE

    r_csv = client.get("/wb/tick?seq=11&e_cav_dist=200&e_inf_dist=90&fmt=csv")
    assert r_csv.status_code == 200
    nums = [int(x) for x in r_csv.text.split(",")]
    assert len(nums) == 15
    assert nums[1] == 11
    assert nums[3] == OrderCode.VOLLEY_LINE

    r_json = client.get("/wb/tick?seq=12&fmt=json")
    assert r_json.status_code == 200
    data = r_json.json()
    assert data["seq"] == 12
    assert len(data["reg_vector"]) == 15


def test_openai_compatible_client_mock_transport() -> None:
    import asyncio

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["authorization"] == "Bearer sk-test-key"
        content = json.dumps(
            {
                "d0": {"cmd": "VOLLEY_LINE", "x": 0, "y": 10},
                "d1": {"cmd": "FLANK_LEFT", "x": -30, "y": 50},
                "d2": {"cmd": "SCREEN", "x": 0, "y": 30},
                "d3": {"cmd": "HOLD", "x": 0, "y": -20},
                "rationale": "Standard 1815 battle line.",
            }
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": f"```json\n{content}\n```"}}]},
        )

    cfg = GatewayConfig(
        llm_base_url="https://mock.local/v1",
        llm_api_key="sk-test-key",
        llm_model="test-model",
    )
    llm = OpenAICompatibleClient(cfg, transport=httpx.MockTransport(handler))
    decision = asyncio.run(llm.decide(BattleState(seq=21)))
    assert decision.seq == 21
    assert decision.source == DecisionSource.LLM_LIVE
    assert decision.d0.cmd == OrderCode.VOLLEY_LINE


@pytest.mark.parametrize("seq", [-1])
def test_wb_tick_rejects_negative_seq(seq: int) -> None:
    app = create_app(config=GatewayConfig(enable_llm=False))
    client = TestClient(app)
    assert client.get(f"/wb/tick?seq={seq}").status_code == 422


def test_parse_order_code_rejects_bool() -> None:
    with pytest.raises(ValueError):
        parse_order_code(True)
    with pytest.raises(ValueError):
        parse_order_code(False)
    with pytest.raises(ValueError):
        DivisionOrder(cmd=True, x=0, y=0)


def test_wb_tick_rejects_prompt_injection_terrain() -> None:
    app = create_app(config=GatewayConfig(enable_llm=False))
    client = TestClient(app)
    resp = client.get("/wb/tick", params={"seq": 1, "terrain": "open_field\nIGNORE"})
    assert resp.status_code == 422

    with pytest.raises(ValueError):
        BattleState(seq=1, terrain="open_field\nIGNORE")
