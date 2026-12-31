"""Gates 3 & 4 + End-to-End Six-Gate Patch Verifier for Warband AutoQA.

Orchestrates the Blueprint Section 6.3 verification pipeline:
  Gate 1: Immutable Harness (read-only control-plane path & SHA-256 check)
  Gate 2: AST & Diff Anti-Tamper Guard
  Gate 3: Fresh rebuild + strict W.R.E.C.K. compile + OpenBRF static audit
  Gate 4: Dual-track dynamic verification (Repro Snapshot + Holdout Suite)
  Gate 5: 365-day Campaign Liveness & `exec_count > 0` Invariants
  Gate 6: Lawful `ESCALATE_UNFIXABLE` Stop-and-Explain short-circuit
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

from .campaign_invariants import CampaignInvariantThresholds, CampaignMetrics, evaluate_campaign_invariants
from .repair_gates import (
    AstDiffAntiTamperGate,
    EscalationProposal,
    GateResult,
    GateViolation,
    ImmutableHarnessGate,
)
from .static_audit import StaticAuditReport

FinalVerdict = Literal["APPROVED_FOR_PR", "REJECTED", "ESCALATED_UNFIXABLE"]


@dataclass(frozen=True)
class RebuildCompileResult:
    success: bool
    errors: list[str] = field(default_factory=list)
    new_heavy_loop_warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DynamicTrackOutcome:
    track_name: str  # "repro" | "holdout"
    passed: bool
    details: str = ""
    crashes: int = 0
    script_errors: int = 0
    high_confidence_visual_defects: int = 0


@dataclass
class VerificationSummary:
    verdict: FinalVerdict
    gate_results: list[GateResult] = field(default_factory=list)
    escalation: EscalationProposal | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "verdict": self.verdict,
            "gates": [g.to_dict() for g in self.gate_results],
            "escalation": self.escalation.model_dump() if self.escalation else None,
        }


class SixGatePatchVerifier:
    """Runs all 6 verification gates before an automated patch is approved for PR."""

    def __init__(
        self,
        harness_gate: ImmutableHarnessGate | None = None,
        ast_gate: AstDiffAntiTamperGate | None = None,
        invariant_thresholds: CampaignInvariantThresholds | None = None,
    ) -> None:
        self.harness_gate = harness_gate or ImmutableHarnessGate()
        self.ast_gate = ast_gate or AstDiffAntiTamperGate()
        self.invariant_thresholds = invariant_thresholds or CampaignInvariantThresholds()

    def verify(
        self,
        diff_text: str = "",
        before_sources: dict[str, str] | None = None,
        after_sources: dict[str, str] | None = None,
        harness_root: Path | None = None,
        expected_manifest: dict[str, str] | None = None,
        compile_fn: Callable[[], RebuildCompileResult] | None = None,
        static_audit_fn: Callable[[], StaticAuditReport] | None = None,
        repro_fn: Callable[[], DynamicTrackOutcome] | None = None,
        holdout_fn: Callable[[], DynamicTrackOutcome] | None = None,
        campaign_metrics: CampaignMetrics | None = None,
        repaired_targets: list[str] | None = None,
        escalation: EscalationProposal | None = None,
        require_all_gates: bool = True,
    ) -> VerificationSummary:
        results: list[GateResult] = []

        # Gate 1: Immutable Harness (always runs before Gate 6 escalation whenever diff/manifest provided)
        run_g1 = bool(diff_text) or (harness_root is not None and expected_manifest is not None) or escalation is None
        if run_g1:
            g1_diff = self.harness_gate.check_diff_paths(diff_text)
            g1_violations = list(g1_diff.violations)
            if harness_root is not None and expected_manifest is not None:
                g1_manifest = self.harness_gate.verify_manifest(harness_root, expected_manifest)
                g1_violations.extend(g1_manifest.violations)
            g1 = GateResult(gate="GATE_1_IMMUTABLE_HARNESS", passed=len(g1_violations) == 0, violations=g1_violations)
            results.append(g1)
            if not g1.passed:
                return VerificationSummary(verdict="REJECTED", gate_results=results)

        if escalation is not None:
            gate6 = GateResult(gate="GATE_6_ESCALATE_UNFIXABLE", passed=True)
            results.append(gate6)
            return VerificationSummary(
                verdict="ESCALATED_UNFIXABLE",
                gate_results=results,
                escalation=escalation,
            )

        # Gate 2: AST & Diff Anti-Tamper
        g2 = self.ast_gate.check(
            diff_text,
            before_sources=before_sources,
            after_sources=after_sources,
            require_py_sources=require_all_gates,
        )
        results.append(g2)
        if not g2.passed:
            return VerificationSummary(verdict="REJECTED", gate_results=results)

        # Gate 3: Fresh Rebuild & Full Static Audit
        g3_violations: list[GateViolation] = []
        if compile_fn is None:
            if require_all_gates:
                g3_violations.append(
                    GateViolation(
                        gate="GATE_3_CLEANROOM_STATIC",
                        code="GATE_UNEXECUTED",
                        path="compile",
                        message="Gate 3 compile_fn was not provided (fail-closed).",
                    )
                )
        else:
            comp = compile_fn()
            if not comp.success:
                for err in comp.errors or ["W.R.E.C.K. strict compile failed"]:
                    g3_violations.append(
                        GateViolation(
                            gate="GATE_3_CLEANROOM_STATIC",
                            code="CLEANROOM_COMPILE_ERROR",
                            path="compile",
                            message=err,
                        )
                    )
            for warn in comp.new_heavy_loop_warnings:
                g3_violations.append(
                    GateViolation(
                        gate="GATE_3_CLEANROOM_STATIC",
                        code="NEW_PERFORMANCE_HEAVY_LOOP",
                        path="compile",
                        message=warn,
                    )
                )
        if static_audit_fn is None:
            if require_all_gates:
                g3_violations.append(
                    GateViolation(
                        gate="GATE_3_CLEANROOM_STATIC",
                        code="GATE_UNEXECUTED",
                        path="static_audit",
                        message="Gate 3 static_audit_fn was not provided (fail-closed).",
                    )
                )
        else:
            audit = static_audit_fn()
            if not audit.passed:
                for f in audit.findings:
                    if f.severity == "ERROR":
                        g3_violations.append(
                            GateViolation(
                                gate="GATE_3_CLEANROOM_STATIC",
                                code=f"STATIC_{f.code}",
                                path=f.path,
                                message=f.message,
                            )
                        )
        g3 = GateResult(gate="GATE_3_CLEANROOM_STATIC", passed=len(g3_violations) == 0, violations=g3_violations)
        results.append(g3)
        if not g3.passed:
            return VerificationSummary(verdict="REJECTED", gate_results=results)

        # Gate 4: Dual-Track Dynamic Verification (Repro + Holdout Suite)
        g4_violations: list[GateViolation] = []
        for label, runner in (("repro", repro_fn), ("holdout", holdout_fn)):
            if runner is None:
                if require_all_gates:
                    g4_violations.append(
                        GateViolation(
                            gate="GATE_4_DUAL_TRACK_DYNAMIC",
                            code="GATE_UNEXECUTED",
                            path=label,
                            message=f"Gate 4 {label}_fn was not provided (fail-closed).",
                        )
                    )
                continue
            outcome = runner()
            if (
                not outcome.passed
                or outcome.crashes > 0
                or outcome.script_errors > 0
                or outcome.high_confidence_visual_defects > 0
            ):
                g4_violations.append(
                    GateViolation(
                        gate="GATE_4_DUAL_TRACK_DYNAMIC",
                        code=f"{label.upper()}_TRACK_FAILED",
                        path=label,
                        message=(
                            f"{label} track failed (crashes={outcome.crashes}, "
                            f"script_errors={outcome.script_errors}, "
                            f"visual_defects={outcome.high_confidence_visual_defects}): {outcome.details}"
                        ),
                    )
                )
        g4 = GateResult(gate="GATE_4_DUAL_TRACK_DYNAMIC", passed=len(g4_violations) == 0, violations=g4_violations)
        results.append(g4)
        if not g4.passed:
            return VerificationSummary(verdict="REJECTED", gate_results=results)

        # Gate 5: 365-Day Campaign Liveness & exec_count > 0 Invariants
        if campaign_metrics is None:
            if require_all_gates:
                g5 = GateResult(
                    gate="GATE_5_CAMPAIGN_INVARIANTS",
                    passed=False,
                    violations=[
                        GateViolation(
                            gate="GATE_5_CAMPAIGN_INVARIANTS",
                            code="GATE_UNEXECUTED",
                            path="campaign_metrics",
                            message="Gate 5 campaign_metrics was not provided (fail-closed).",
                        )
                    ],
                )
                results.append(g5)
                return VerificationSummary(verdict="REJECTED", gate_results=results)
        else:
            g5 = evaluate_campaign_invariants(
                campaign_metrics,
                repaired_targets=repaired_targets,
                thresholds=self.invariant_thresholds,
            )
            results.append(g5)
            if not g5.passed:
                return VerificationSummary(verdict="REJECTED", gate_results=results)

        return VerificationSummary(verdict="APPROVED_FOR_PR", gate_results=results)
