"""FastAPI application exposing /health, /config, and /wb/tick."""

from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from fastapi import FastAPI, Query
from fastapi.responses import PlainTextResponse, Response

from .config import GatewayConfig, load_config
from .llm_client import CommanderLLMClient, OpenAICompatibleClient
from .models import BattleState
from .protocol import FormatType, encode_decision
from .scheduler import LatestWinsScheduler


def create_app(
    config: GatewayConfig | None = None,
    llm_client: CommanderLLMClient | None = None,
) -> FastAPI:
    cfg = config if config is not None else load_config()
    if llm_client is None and cfg.llm_configured():
        llm_client = OpenAICompatibleClient(cfg)
    scheduler = LatestWinsScheduler(llm_client=llm_client)

    app = FastAPI(title="Warband Quick Battle LLM Commander", version="0.1.0")
    app.state.config = cfg
    app.state.scheduler = scheduler

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "llm_configured": cfg.llm_configured(),
            "model": cfg.llm_model,
            "scheduler": asdict(scheduler.stats()),
        }

    @app.get("/config")
    async def get_config() -> dict[str, object]:
        return cfg.masked_dict()

    @app.get("/wb/tick")
    async def wb_tick(
        seq: int = Query(ge=0),
        inf_n: int = Query(default=60, ge=0, le=1000),
        cav_n: int = Query(default=16, ge=0, le=1000),
        skirm_n: int = Query(default=20, ge=0, le=1000),
        art_n: int = Query(default=6, ge=0, le=100),
        e_inf_n: int = Query(default=60, ge=0, le=1000),
        e_cav_n: int = Query(default=16, ge=0, le=1000),
        e_skirm_n: int = Query(default=20, ge=0, le=1000),
        e_art_n: int = Query(default=6, ge=0, le=100),
        e_inf_dist: int = Query(default=150, ge=0, le=1000),
        e_cav_dist: int = Query(default=180, ge=0, le=1000),
        morale: int = Query(default=75, ge=0, le=100),
        ai_x: int = Query(default=0, ge=-500, le=500),
        ai_y: int = Query(default=0, ge=-500, le=500),
        enemy_x: int = Query(default=0, ge=-500, le=500),
        enemy_y: int = Query(default=150, ge=-500, le=500),
        terrain: str = Query(default="open_field", max_length=32, pattern=r"^[a-zA-Z0-9_-]+$"),
        sync: Literal[0, 1] = Query(default=0),
        fmt: FormatType | None = Query(default=None),
    ):
        state = BattleState(
            seq=seq,
            inf_n=inf_n,
            cav_n=cav_n,
            skirm_n=skirm_n,
            art_n=art_n,
            e_inf_n=e_inf_n,
            e_cav_n=e_cav_n,
            e_skirm_n=e_skirm_n,
            e_art_n=e_art_n,
            e_inf_dist=e_inf_dist,
            e_cav_dist=e_cav_dist,
            morale=morale,
            ai_x=ai_x,
            ai_y=ai_y,
            enemy_x=enemy_x,
            enemy_y=enemy_y,
            terrain=terrain,
        )
        decision = await scheduler.decide_sync(state) if sync == 1 else scheduler.submit_and_get(state)
        out_fmt = fmt or cfg.default_format
        encoded = encode_decision(decision, fmt=out_fmt)
        if out_fmt == "json":
            return Response(content=encoded, media_type="application/json")
        return PlainTextResponse(content=encoded)

    return app


app = create_app()
