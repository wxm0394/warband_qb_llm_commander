"""Tests for non-blocking latest-wins scheduler."""

import asyncio

from gateway.models import BattleState, CommanderDecision, DecisionSource, DivisionOrder, OrderCode
from gateway.scheduler import LatestWinsScheduler


class _DelayedFakeLLM:
    def __init__(self, delay_s: float = 0.05) -> None:
        self.delay_s = delay_s
        self.seen_seqs: list[int] = []

    async def decide(self, state: BattleState) -> CommanderDecision:
        self.seen_seqs.append(state.seq)
        await asyncio.sleep(self.delay_s)
        return CommanderDecision(
            seq=state.seq,
            source=DecisionSource.LLM_LIVE,
            d0=DivisionOrder(cmd=OrderCode.FORM_SQUARE, x=state.seq, y=0),
            d1=DivisionOrder(cmd=OrderCode.CHARGE, x=10, y=20),
            d2=DivisionOrder(cmd=OrderCode.SCREEN, x=0, y=15),
            d3=DivisionOrder(cmd=OrderCode.HOLD, x=0, y=-20),
        )


class _FailingFakeLLM:
    async def decide(self, state: BattleState) -> CommanderDecision:
        raise TimeoutError("upstream timed out")


def test_scheduler_returns_fallback_immediately_and_discards_stale() -> None:
    async def _run() -> None:
        fake = _DelayedFakeLLM(delay_s=0.04)
        scheduler = LatestWinsScheduler(llm_client=fake)

        r1 = scheduler.submit_and_get(BattleState(seq=1))
        assert r1.source == DecisionSource.FALLBACK

        # Let worker task start executing seq=1 before newer ticks arrive
        await asyncio.sleep(0)

        r2 = scheduler.submit_and_get(BattleState(seq=2))
        r3 = scheduler.submit_and_get(BattleState(seq=3))
        assert r2.source == DecisionSource.FALLBACK
        assert r3.source == DecisionSource.FALLBACK

        await scheduler.wait_idle()
        stats = scheduler.stats()
        assert stats.discarded_stale >= 1
        assert stats.completed_llm == 1
        assert stats.cached_seq == 3
        assert fake.seen_seqs == [1, 3]

        r4 = scheduler.submit_and_get(BattleState(seq=4))
        assert r4.source == DecisionSource.LLM_CACHED
        assert r4.seq == 4
        assert r4.d0.x == 3  # Came from cached seq=3 decision

    asyncio.run(_run())


def test_scheduler_falls_back_on_llm_error() -> None:
    async def _run() -> None:
        scheduler = LatestWinsScheduler(llm_client=_FailingFakeLLM())
        res = await scheduler.decide_sync(BattleState(seq=9, e_cav_n=12, e_cav_dist=20))
        assert res.source == DecisionSource.FALLBACK
        assert res.d0.cmd == OrderCode.FORM_SQUARE
        assert scheduler.stats().failed_llm == 1

    asyncio.run(_run())


def test_scheduler_resets_cache_on_new_battle_seq_wrap() -> None:
    async def _run() -> None:
        fake = _DelayedFakeLLM(delay_s=0.01)
        scheduler = LatestWinsScheduler(llm_client=fake)

        r_old = scheduler.submit_and_get(BattleState(seq=100))
        assert r_old.source == DecisionSource.FALLBACK
        await scheduler.wait_idle()
        assert scheduler.stats().cached_seq == 100

        # New battle starts and seq wraps back to 1
        r_new = scheduler.submit_and_get(BattleState(seq=1))
        assert r_new.source == DecisionSource.FALLBACK
        assert scheduler.stats().cached_seq == -1
        assert scheduler.stats().latest_seq == 1

        await scheduler.wait_idle()
        assert scheduler.stats().cached_seq == 1
        assert fake.seen_seqs == [100, 1]
        await scheduler.close()

    asyncio.run(_run())


def test_scheduler_degrades_to_fallback_when_cache_too_old() -> None:
    class _OneShotFakeLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def decide(self, state: BattleState) -> CommanderDecision:
            self.calls += 1
            if self.calls == 1:
                return CommanderDecision(
                    seq=state.seq,
                    source=DecisionSource.LLM_LIVE,
                    d0=DivisionOrder(cmd=OrderCode.VOLLEY_LINE, x=0, y=0),
                    d1=DivisionOrder(cmd=OrderCode.HOLD, x=0, y=0),
                    d2=DivisionOrder(cmd=OrderCode.SCREEN, x=0, y=15),
                    d3=DivisionOrder(cmd=OrderCode.HOLD, x=0, y=-20),
                )
            raise TimeoutError("llm down")

    async def _run() -> None:
        scheduler = LatestWinsScheduler(llm_client=_OneShotFakeLLM(), max_cache_age_ticks=5)

        r10 = await scheduler.decide_sync(BattleState(seq=10))
        assert r10.source == DecisionSource.LLM_LIVE

        r15 = scheduler.submit_and_get(BattleState(seq=15))
        assert r15.source == DecisionSource.LLM_CACHED

        r16 = scheduler.submit_and_get(BattleState(seq=16, e_cav_n=20, e_cav_dist=20))
        assert r16.source == DecisionSource.FALLBACK
        assert r16.d0.cmd == OrderCode.FORM_SQUARE

        await scheduler.wait_idle()
        await scheduler.close()

    asyncio.run(_run())
