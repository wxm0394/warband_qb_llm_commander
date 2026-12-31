"""Non-blocking latest-wins scheduler that discards stale LLM responses."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from .fallback_commander import decide_fallback
from .llm_client import CommanderLLMClient
from .models import BattleState, CommanderDecision, DecisionSource

logger = logging.getLogger(__name__)


@dataclass
class SchedulerStats:
    latest_seq: int = -1
    cached_seq: int = -1
    in_flight: bool = False
    completed_llm: int = 0
    discarded_stale: int = 0
    failed_llm: int = 0


class LatestWinsScheduler:
    """Returns immediately on game ticks and updates cached orders from the newest seq only."""

    def __init__(
        self,
        llm_client: CommanderLLMClient | None = None,
        max_cache_age_ticks: int = 5,
    ) -> None:
        self._llm_client = llm_client
        self._max_cache_age_ticks = max_cache_age_ticks
        self._cached: CommanderDecision | None = None
        self._latest_seq: int = -1
        self._pending_state: BattleState | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._stats = SchedulerStats()

    def _reset_if_new_battle(self, seq: int) -> None:
        if seq <= 1 and self._latest_seq > 1:
            self._latest_seq = -1
            self._cached = None
            self._pending_state = None
            if self._worker_task is not None and not self._worker_task.done():
                self._worker_task.cancel()
            self._worker_task = None

    def stats(self) -> SchedulerStats:
        return SchedulerStats(
            latest_seq=self._latest_seq,
            cached_seq=self._cached.seq if self._cached is not None else -1,
            in_flight=self._worker_task is not None and not self._worker_task.done(),
            completed_llm=self._stats.completed_llm,
            discarded_stale=self._stats.discarded_stale,
            failed_llm=self._stats.failed_llm,
        )

    def _current_response(self, state: BattleState) -> CommanderDecision:
        if (
            self._cached is not None
            and 0 <= (state.seq - self._cached.seq) <= self._max_cache_age_ticks
        ):
            return self._cached.model_copy(
                update={
                    "seq": state.seq,
                    "source": DecisionSource.LLM_CACHED,
                }
            )
        return decide_fallback(state)

    def submit_and_get(self, state: BattleState) -> CommanderDecision:
        """Non-blocking path: schedule latest state if newer, return cached or fallback immediately."""
        self._reset_if_new_battle(state.seq)
        if state.seq >= self._latest_seq:
            self._latest_seq = state.seq
            if self._llm_client is not None:
                self._pending_state = state
                self._ensure_worker()
        return self._current_response(state)

    async def decide_sync(self, state: BattleState) -> CommanderDecision:
        """Optional synchronous debug path (sync=1) awaiting the LLM with fallback on error."""
        self._reset_if_new_battle(state.seq)
        if state.seq >= self._latest_seq:
            self._latest_seq = state.seq
        if self._llm_client is None:
            return decide_fallback(state)
        try:
            decision = await self._llm_client.decide(state)
            if decision.seq < self._latest_seq:
                self._stats.discarded_stale += 1
                return self._current_response(state)
            self._cached = decision
            self._stats.completed_llm += 1
            return decision
        except Exception as exc:
            logger.warning("Sync LLM call failed for seq=%s: %s", state.seq, exc)
            self._stats.failed_llm += 1
            return self._current_response(state)

    def _ensure_worker(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._drain_loop())

    async def _drain_loop(self) -> None:
        assert self._llm_client is not None
        while self._pending_state is not None:
            state = self._pending_state
            self._pending_state = None
            try:
                decision = await self._llm_client.decide(state)
            except Exception as exc:
                logger.warning("Async LLM call failed for seq=%s: %s", state.seq, exc)
                self._stats.failed_llm += 1
                continue

            # Discard stale responses if a newer seq arrived or was already cached
            if decision.seq < self._latest_seq or (
                self._cached is not None and decision.seq < self._cached.seq
            ):
                self._stats.discarded_stale += 1
                continue

            self._cached = decision
            self._stats.completed_llm += 1

    async def wait_idle(self) -> None:
        if self._worker_task is not None and not self._worker_task.done():
            await self._worker_task

    async def close(self) -> None:
        self._pending_state = None
        if self._worker_task is not None and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        self._worker_task = None
