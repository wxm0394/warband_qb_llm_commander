"""Gate 5: 365-day Campaign Liveness and Business Invariant Assertions.

Implements Blueprint Section 6.3 Gate 5:
Passing regression requires not only "zero crashes, zero SCRIPT ERROR", but also positive
365-day campaign health invariants proving no core system was hollowed out or disabled:
- Active factions within healthy range
- Active lord parties within healthy range
- Continuous caravan & bandit spawns (`> 0`)
- Real kingdom diplomacy/war or siege settlements (`> 0`)
- Repaired scripts/triggers actually executed (`exec_count > 0`)
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, Field

from .repair_gates import GateResult, GateViolation


class CampaignMetrics(BaseModel):
    days_simulated: int = Field(ge=0)
    crash_count: int = Field(default=0, ge=0)
    script_error_count: int = Field(default=0, ge=0)
    active_factions: int = Field(ge=0)
    active_lord_parties: int = Field(ge=0)
    caravan_spawns: int = Field(ge=0)
    bandit_spawns: int = Field(ge=0)
    wars_or_sieges: int = Field(ge=0)
    repaired_target_exec_counts: dict[str, int] = Field(default_factory=dict)


@dataclass(frozen=True)
class CampaignInvariantThresholds:
    min_days: int = 365
    min_active_factions: int = 2
    max_active_factions: int = 32
    min_lord_parties: int = 10
    min_caravan_spawns: int = 1
    min_bandit_spawns: int = 1
    min_wars_or_sieges: int = 1


def evaluate_campaign_invariants(
    metrics: CampaignMetrics,
    repaired_targets: list[str] | None = None,
    thresholds: CampaignInvariantThresholds | None = None,
) -> GateResult:
    """Evaluate Gate 5 campaign liveness & `exec_count > 0` invariants."""
    th = thresholds or CampaignInvariantThresholds()
    violations: list[GateViolation] = []

    if metrics.crash_count > 0:
        violations.append(
            GateViolation(
                gate="GATE_5_CAMPAIGN_INVARIANTS",
                code="RUNTIME_CRASH_PRESENT",
                path="campaign",
                message=f"Observed {metrics.crash_count} runtime crash(es) during campaign run.",
            )
        )
    if metrics.script_error_count > 0:
        violations.append(
            GateViolation(
                gate="GATE_5_CAMPAIGN_INVARIANTS",
                code="SCRIPT_ERROR_PRESENT",
                path="rgl_log.txt",
                message=f"Observed {metrics.script_error_count} SCRIPT ERROR(s) during campaign run.",
            )
        )
    if metrics.days_simulated < th.min_days:
        violations.append(
            GateViolation(
                gate="GATE_5_CAMPAIGN_INVARIANTS",
                code="INSUFFICIENT_CAMPAIGN_DAYS",
                path="campaign",
                message=f"Simulated {metrics.days_simulated} days < required {th.min_days} days.",
            )
        )
    if not (th.min_active_factions <= metrics.active_factions <= th.max_active_factions):
        violations.append(
            GateViolation(
                gate="GATE_5_CAMPAIGN_INVARIANTS",
                code="FACTION_COUNT_OUT_OF_RANGE",
                path="campaign",
                message=(
                    f"Active factions={metrics.active_factions} outside healthy range "
                    f"[{th.min_active_factions}, {th.max_active_factions}]."
                ),
            )
        )
    if metrics.active_lord_parties < th.min_lord_parties:
        violations.append(
            GateViolation(
                gate="GATE_5_CAMPAIGN_INVARIANTS",
                code="LORD_PARTIES_COLLAPSED",
                path="campaign",
                message=f"Active lord parties={metrics.active_lord_parties} < minimum {th.min_lord_parties}.",
            )
        )
    if metrics.caravan_spawns < th.min_caravan_spawns:
        violations.append(
            GateViolation(
                gate="GATE_5_CAMPAIGN_INVARIANTS",
                code="ECONOMY_CARAVANS_STALLED",
                path="campaign",
                message=f"Caravan spawns={metrics.caravan_spawns} < minimum {th.min_caravan_spawns}.",
            )
        )
    if metrics.bandit_spawns < th.min_bandit_spawns:
        violations.append(
            GateViolation(
                gate="GATE_5_CAMPAIGN_INVARIANTS",
                code="BANDIT_SPAWNS_STALLED",
                path="campaign",
                message=f"Bandit spawns={metrics.bandit_spawns} < minimum {th.min_bandit_spawns}.",
            )
        )
    if metrics.wars_or_sieges < th.min_wars_or_sieges:
        violations.append(
            GateViolation(
                gate="GATE_5_CAMPAIGN_INVARIANTS",
                code="DIPLOMACY_WAR_STALLED",
                path="campaign",
                message=f"Kingdom wars/sieges={metrics.wars_or_sieges} < minimum {th.min_wars_or_sieges}.",
            )
        )

    targets = repaired_targets if repaired_targets is not None else list(metrics.repaired_target_exec_counts.keys())
    for target in targets:
        count = metrics.repaired_target_exec_counts.get(target, 0)
        if count <= 0:
            violations.append(
                GateViolation(
                    gate="GATE_5_CAMPAIGN_INVARIANTS",
                    code="REPAIRED_TARGET_NEVER_EXECUTED",
                    path=target,
                    message=f"Repaired script/trigger `{target}` has exec_count={count} (must be > 0 to prove not hollowed/bypassed).",
                )
            )

    return GateResult(
        gate="GATE_5_CAMPAIGN_INVARIANTS",
        passed=len(violations) == 0,
        violations=violations,
    )
