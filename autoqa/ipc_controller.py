"""Local HTTP bidirectional IPC controller for Pure Native Linux Warband AutoQA.

Implements Blueprint Section 4.1 & 4.2:
- Pipe-delimited integer response with explicit `Content-Length` header:
    `MAGIC_HEADER|CMD_ID|HAS_MORE_FLAG|arg0|arg1|arg2`
- `GET /heartbeat`: receives overworld/mission telemetry, advances 365-day stress planner,
  updates watchdog timestamp, and returns the next queued command.
- `GET /pull`: immediate queue-drain endpoint called by the engine when `HAS_MORE_FLAG == 1`.
- `POST /enqueue`: pushes one or more commands onto the FIFO queue.
- `GET /status`: live telemetry, queue depth, and planner checkpoint state.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import asdict, dataclass, field
from enum import IntEnum
from typing import Callable

from fastapi import FastAPI, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

AUTOQA_MAGIC_HEADER = 900101
STATE_STUDIO = 4
MAX_IPC_QUEUE_SIZE = 64


class AutoQACmd(IntEnum):
    NOOP = 0
    REST_HOURS = 10
    PATROL_CENTER = 20
    START_BATTLE = 30
    START_DIALOG = 40
    PREPARE_QUICKSAVE = 50
    FINISH_MISSION = 60
    STUDIO_CAPTURE = 70
    ENTER_STUDIO = 71


class AutoQACommand(BaseModel):
    cmd_id: AutoQACmd
    arg0: int = 0
    arg1: int = 0
    arg2: int = 0


class EnqueueRequest(BaseModel):
    commands: list[AutoQACommand] = Field(min_length=1)


@dataclass
class TelemetrySnapshot:
    day: int = 0
    hour: int = 0
    state: int = 1
    x: int = 0
    y: int = 0
    parties: int = 0
    hp: int = 100
    gold: int = 0
    ready_save: int = 0
    received_at: float = 0.0


def encode_ipc_command(cmd: AutoQACommand, has_more: bool) -> str:
    """Encode 6-field pipe-delimited integer wire message with MAGIC_HEADER."""
    fields = [
        AUTOQA_MAGIC_HEADER,
        int(cmd.cmd_id),
        1 if has_more else 0,
        int(cmd.arg0),
        int(cmd.arg1),
        int(cmd.arg2),
    ]
    return "|".join(str(v) for v in fields)


def decode_ipc_command(line: str) -> tuple[AutoQACommand, bool]:
    parts = line.strip().split("|")
    if len(parts) != 6:
        raise ValueError(f"Expected 6 IPC fields, got {len(parts)}: {line!r}")
    nums = [int(p) for p in parts]
    if nums[0] != AUTOQA_MAGIC_HEADER:
        raise ValueError(f"Invalid MAGIC_HEADER: {nums[0]} != {AUTOQA_MAGIC_HEADER}")
    cmd = AutoQACommand(cmd_id=AutoQACmd(nums[1]), arg0=nums[3], arg1=nums[4], arg2=nums[5])
    return cmd, bool(nums[2])


@dataclass
class CampaignStressPlanner:
    """365-day campaign stress-test state machine (Section 4.2)."""

    target_days: int = 365
    rest_chunk_hours: int = 24
    time_speed_multiplier: int = 15
    patrol_interval_days: int = 7
    quicksave_interval_days: int = 30
    patrol_party_ids: list[int] = field(default_factory=lambda: [10, 11, 12])
    milestone_days: tuple[int, ...] = (1, 30, 90, 180, 365)
    milestone_scene_id: int = 0
    milestone_enemy_troop_id: int = 0

    last_patrol_day: int = -1
    last_quicksave_day: int = 0
    completed_milestones: set[int] = field(default_factory=set)
    _patrol_cursor: int = 0

    def plan_next(self, telemetry: TelemetrySnapshot) -> list[AutoQACommand]:
        """Return next command batch for an idle overworld heartbeat."""
        if telemetry.state != 1 or telemetry.day > self.target_days:
            return []

        cmds: list[AutoQACommand] = []

        # 1. Periodic 30-day quicksave checkpoint (also covers milestone days 30/90/180/365)
        if telemetry.day - self.last_quicksave_day >= self.quicksave_interval_days:
            self.last_quicksave_day = telemetry.day
            cmds.append(AutoQACommand(cmd_id=AutoQACmd.PREPARE_QUICKSAVE))
            return cmds

        # 2. Milestone battle stress check (if scene configured)
        if (
            self.milestone_scene_id > 0
            and telemetry.day in self.milestone_days
            and telemetry.day not in self.completed_milestones
        ):
            self.completed_milestones.add(telemetry.day)
            cmds.append(
                AutoQACommand(
                    cmd_id=AutoQACmd.START_BATTLE,
                    arg0=self.milestone_scene_id,
                    arg1=self.milestone_enemy_troop_id,
                )
            )
            return cmds

        # Stop advancing campaign time once target_days is reached and final checkpoints are done
        if telemetry.day >= self.target_days:
            return cmds

        # 3. Periodic overworld center patrol every N days to trigger proximity/region events
        if (
            self.patrol_party_ids
            and telemetry.day > 0
            and telemetry.day - self.last_patrol_day >= self.patrol_interval_days
        ):
            self.last_patrol_day = telemetry.day
            target_party = self.patrol_party_ids[self._patrol_cursor % len(self.patrol_party_ids)]
            self._patrol_cursor += 1
            cmds.append(AutoQACommand(cmd_id=AutoQACmd.PATROL_CENTER, arg0=target_party))

        # 4. High-speed non-attackable rest_for_hours world progression
        cmds.append(
            AutoQACommand(
                cmd_id=AutoQACmd.REST_HOURS,
                arg0=self.rest_chunk_hours,
                arg1=self.time_speed_multiplier,
                arg2=0,
            )
        )
        return cmds


class AutoQAIPCState:
    def __init__(
        self,
        planner: CampaignStressPlanner | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.queue: deque[AutoQACommand] = deque(maxlen=MAX_IPC_QUEUE_SIZE)
        self.planner = planner
        self.clock = clock
        self.last_telemetry = TelemetrySnapshot()
        self.heartbeat_count: int = 0
        self.last_heartbeat_ts: float = 0.0
        self.pull_count: int = 0
        self.ready_quicksave_events: int = 0

    def enqueue(self, cmds: list[AutoQACommand]) -> None:
        for c in cmds:
            self.queue.append(c)

    def pop_encoded(self) -> str:
        if not self.queue:
            return encode_ipc_command(AutoQACommand(cmd_id=AutoQACmd.NOOP), has_more=False)
        cmd = self.queue.popleft()
        has_more = len(self.queue) > 0
        return encode_ipc_command(cmd, has_more=has_more)


def _pipe_response(body: str) -> PlainTextResponse:
    # Explicit Content-Length header required by Warband's libcurl HTTP parser (Section 4.1)
    return PlainTextResponse(
        content=body,
        headers={"Content-Length": str(len(body.encode("ascii")))},
    )


def create_ipc_app(
    planner: CampaignStressPlanner | None = None,
    clock: Callable[[], float] = time.monotonic,
    target_days: int | None = None,
) -> FastAPI:
    if planner is None and target_days is not None:
        planner = CampaignStressPlanner(target_days=target_days)
    state = AutoQAIPCState(planner=planner, clock=clock)
    app = FastAPI(title="Warband AutoQA Local HTTP IPC Controller", version="0.2.0")
    app.state.ipc = state

    @app.get("/heartbeat")
    async def heartbeat(
        day: int = Query(default=0),
        hour: int = Query(default=0),
        state_code: int = Query(default=1, alias="state"),
        x: int = Query(default=0),
        y: int = Query(default=0),
        parties: int = Query(default=0),
        hp: int = Query(default=100),
        gold: int = Query(default=0),
        ready_save: int = Query(default=0),
    ) -> PlainTextResponse:
        now = state.clock()
        clamped_day = max(0, day)
        clamped_hour = max(0, min(24, hour))
        clamped_hp = max(0, min(100, hp))
        clamped_parties = max(0, parties)
        clamped_ready_save = 1 if ready_save else 0
        snap = TelemetrySnapshot(
            day=clamped_day,
            hour=clamped_hour,
            state=state_code,
            x=x,
            y=y,
            parties=clamped_parties,
            hp=clamped_hp,
            gold=gold,
            ready_save=clamped_ready_save,
            received_at=now,
        )
        state.last_telemetry = snap
        state.heartbeat_count += 1
        state.last_heartbeat_ts = now
        if clamped_ready_save == 1:
            state.ready_quicksave_events += 1
            return _pipe_response(encode_ipc_command(AutoQACommand(cmd_id=AutoQACmd.NOOP), has_more=False))

        # Studio acknowledgement heartbeat must not pop queued commands to avoid
        # same-frame double-dequeue racing with client HAS_MORE_FLAG -> /pull.
        if state_code == STATE_STUDIO:
            return _pipe_response(encode_ipc_command(AutoQACommand(cmd_id=AutoQACmd.NOOP), has_more=False))

        if not state.queue and state.planner is not None:
            planned = state.planner.plan_next(snap)
            if planned:
                state.enqueue(planned)

        return _pipe_response(state.pop_encoded())

    @app.get("/pull")
    async def pull() -> PlainTextResponse:
        state.pull_count += 1
        return _pipe_response(state.pop_encoded())

    @app.post("/enqueue")
    async def enqueue(req: EnqueueRequest) -> dict[str, int]:
        state.enqueue(req.commands)
        return {"queued": len(req.commands), "queue_depth": len(state.queue)}

    @app.get("/status")
    async def status() -> dict[str, object]:
        now = state.clock()
        age = (now - state.last_telemetry.received_at) if state.heartbeat_count > 0 else None
        return {
            "heartbeat_count": state.heartbeat_count,
            "last_heartbeat_ts": state.last_heartbeat_ts,
            "pull_count": state.pull_count,
            "queue_depth": len(state.queue),
            "ready_quicksave_events": state.ready_quicksave_events,
            "seconds_since_heartbeat": age,
            "telemetry": asdict(state.last_telemetry),
        }

    return app


app = create_ipc_app()


def main() -> None:
    import os
    import uvicorn

    host = os.environ.get("AUTOQA_IPC_HOST", "0.0.0.0")
    port = int(os.environ.get("AUTOQA_IPC_PORT", "8090"))
    target_days = int(os.environ.get("AUTOQA_TARGET_DAYS", "365"))
    app = create_ipc_app(planner=CampaignStressPlanner(target_days=target_days))
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
