"""End-to-end AutoQA Orchestrator & AI Coding Agent Repair Loop.

Implements Blueprint Section 6.3 end-to-end closed loop:
  1. Stage 1–3 Evidence Collection -> structured `BugTicket` JSON
  2. Pre-flight Gate 6 short-circuit if `ticket.escalate_unfixable` is True
  3. Iterative AI Coding Agent patch proposal (`CodingAgentClient` or custom callable)
  4. `SixGatePatchVerifier` verification (Gates 1–6)
  5. Feedback-driven retry on `REJECTED` up to `max_attempts`
  6. Lawful `ESCALATE_UNFIXABLE` escalation when retries exhaust or agent proposes escalation
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

import httpx

from .bug_ticket import BugTicket
from .campaign_invariants import CampaignMetrics
from .patch_verifier import (
    DynamicTrackOutcome,
    RebuildCompileResult,
    SixGatePatchVerifier,
    VerificationSummary,
)
from .repair_gates import EscalationProposal
from .static_audit import StaticAuditReport

LoopStatus = Literal["APPROVED_FOR_PR", "ESCALATED_UNFIXABLE"]

_DIFF_FENCE_RE = re.compile(r"```(?:diff|patch)?\s*(.*?)\s*```", re.DOTALL)


@dataclass(frozen=True)
class AgentPatchProposal:
    """Output of a single AI Coding Agent repair attempt."""

    diff_text: str = ""
    before_sources: dict[str, str] = field(default_factory=dict)
    after_sources: dict[str, str] = field(default_factory=dict)
    escalation: EscalationProposal | None = None
    rationale: str = ""


@dataclass
class RepairAttemptRecord:
    attempt: int
    verdict: str
    rationale: str = ""
    violations: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class RepairLoopResult:
    ticket_id: str
    status: LoopStatus
    attempts_used: int
    final_diff: str = ""
    final_summary: VerificationSummary | None = None
    escalation: EscalationProposal | None = None
    history: list[RepairAttemptRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "status": self.status,
            "attempts_used": self.attempts_used,
            "final_diff": self.final_diff,
            "final_summary": self.final_summary.to_dict() if self.final_summary else None,
            "escalation": self.escalation.model_dump() if self.escalation else None,
            "history": [
                {
                    "attempt": h.attempt,
                    "verdict": h.verdict,
                    "rationale": h.rationale,
                    "violations": h.violations,
                }
                for h in self.history
            ],
        }


class CodingAgentClient:
    """OpenAI-compatible HTTP client for requesting unified-diff repairs or lawful escalation."""

    SYSTEM_PROMPT = (
        "You are an automated Mount & Blade: Warband Module System repair agent. "
        "Given a verified JSON BugTicket and any prior gate rejection feedback, return ONLY strict JSON: "
        '{"action":"PATCH","diff":"<unified git diff>","rationale":"..."} '
        "OR if the fault is outside Module System code (e.g., 32-bit engine heap, OpenGL driver, 3D mesh/UV art): "
        '{"action":"ESCALATE_UNFIXABLE","reason_code":"MISSING_3D_ART_SOURCE|MISSING_DDS_SOURCE|'
        'ENGINE_32BIT_HARD_LIMIT|OPENGL_DRIVER_DEFECT|AMBIGUOUS_DESIGN_SPEC",'
        '"explanation":"...","evidence_refs":["..."]}. '
        "Never modify autoqa/, docker/, scripts/, tests/, or plugin_autotest_harness.py. "
        "Never suppress errors by deleting scripts or short-circuiting triggers."
    )

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.transport = transport

    def propose_patch(
        self,
        ticket: BugTicket,
        feedback: list[dict[str, Any]] | None = None,
    ) -> AgentPatchProposal:
        user_payload: dict[str, Any] = {"bug_ticket": ticket.model_dump()}
        if feedback:
            user_payload["previous_gate_rejections"] = feedback

        body = {
            "model": self.model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=self.timeout_s, transport=self.transport) as client:
            resp = client.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"]
        return parse_agent_response(raw, ticket_id=ticket.ticket_id)


def parse_agent_response(raw_text: str, ticket_id: str = "WB-UNKNOWN") -> AgentPatchProposal:
    """Parse JSON (or fenced JSON/diff) response from a Coding Agent."""
    text = raw_text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    json_str = m.group(1) if m else text
    try:
        data = json.loads(json_str)
    except json.JSONDecodeError:
        dm = _DIFF_FENCE_RE.search(text)
        return AgentPatchProposal(diff_text=dm.group(1) if dm else text, rationale="raw-diff-fallback")

    action = str(data.get("action", "PATCH")).upper()
    if action == "ESCALATE_UNFIXABLE":
        explanation = str(data.get("explanation", "Agent escalated unfixable defect outside Module System scope."))
        if len(explanation) < 10:
            explanation = f"{explanation} (unfixable outside Module System scope)"
        refs = [str(e) for e in (data.get("evidence_refs") or []) if str(e).strip()] or [ticket_id]
        esc = EscalationProposal(
            ticket_id=str(data.get("ticket_id", ticket_id)),
            reason_code=data.get("reason_code", "AMBIGUOUS_DESIGN_SPEC"),
            explanation=explanation,
            evidence_refs=refs,
        )
        return AgentPatchProposal(escalation=esc, rationale=esc.explanation)

    return AgentPatchProposal(
        diff_text=str(data.get("diff", "")),
        before_sources=dict(data.get("before_sources") or {}),
        after_sources=dict(data.get("after_sources") or {}),
        rationale=str(data.get("rationale", "")),
    )


def _infer_escalation_reason(ticket: BugTicket) -> Literal[
    "MISSING_3D_ART_SOURCE",
    "MISSING_DDS_SOURCE",
    "ENGINE_32BIT_HARD_LIMIT",
    "OPENGL_DRIVER_DEFECT",
    "AMBIGUOUS_DESIGN_SPEC",
]:
    if ticket.category == "CRASH_OR_HANG":
        bucket = str(ticket.crash_triage.get("classification", ""))
        if bucket == "OPENGL_MESA_DRIVER":
            return "OPENGL_DRIVER_DEFECT"
        return "ENGINE_32BIT_HARD_LIMIT"
    if ticket.category == "VISUAL_DEFECT":
        return "MISSING_3D_ART_SOURCE"
    if ticket.category == "ASSET_STATIC":
        return "MISSING_DDS_SOURCE"
    return "AMBIGUOUS_DESIGN_SPEC"


class AutoQARepairOrchestrator:
    """Drives the closed-loop BugTicket -> Coding Agent -> SixGatePatchVerifier cycle."""

    def __init__(
        self,
        verifier: SixGatePatchVerifier | None = None,
        max_attempts: int = 3,
    ) -> None:
        self.verifier = verifier or SixGatePatchVerifier()
        self.max_attempts = max(1, max_attempts)

    def run_repair_loop(
        self,
        ticket: BugTicket,
        agent_fn: Callable[[BugTicket, list[dict[str, Any]]], AgentPatchProposal],
        harness_root: Path | None = None,
        expected_manifest: dict[str, str] | None = None,
        compile_fn: Callable[[str], RebuildCompileResult] | None = None,
        static_audit_fn: Callable[[str], StaticAuditReport] | None = None,
        repro_fn: Callable[[str], DynamicTrackOutcome] | None = None,
        holdout_fn: Callable[[str], DynamicTrackOutcome] | None = None,
        metrics_fn: Callable[[str], CampaignMetrics] | None = None,
        repaired_targets: list[str] | None = None,
    ) -> RepairLoopResult:
        """Execute up to `max_attempts` repair cycles with full 6-gate anti-cheating verification."""
        if ticket.escalate_unfixable:
            explanation = ticket.escalate_reason or ticket.title
            if len(explanation) < 10:
                explanation = f"{explanation} (escalated by pre-flight triage)"
            evidence = [ticket.root_cause_hypothesis or ticket.ticket_id]
            if ticket.crash_triage.get("backtrace_path"):
                evidence.append(str(ticket.crash_triage["backtrace_path"]))
            esc = EscalationProposal(
                ticket_id=ticket.ticket_id,
                reason_code=_infer_escalation_reason(ticket),
                explanation=explanation,
                evidence_refs=evidence,
            )
            summary = self.verifier.verify(escalation=esc)
            return RepairLoopResult(
                ticket_id=ticket.ticket_id,
                status="ESCALATED_UNFIXABLE",
                attempts_used=0,
                final_summary=summary,
                escalation=esc,
            )

        history: list[RepairAttemptRecord] = []
        feedback: list[dict[str, Any]] = []
        last_summary: VerificationSummary | None = None

        for attempt in range(1, self.max_attempts + 1):
            proposal = agent_fn(ticket, list(feedback))

            if proposal.escalation is not None:
                summary = self.verifier.verify(escalation=proposal.escalation)
                history.append(
                    RepairAttemptRecord(
                        attempt=attempt,
                        verdict=summary.verdict,
                        rationale=proposal.rationale,
                    )
                )
                return RepairLoopResult(
                    ticket_id=ticket.ticket_id,
                    status="ESCALATED_UNFIXABLE",
                    attempts_used=attempt,
                    final_summary=summary,
                    escalation=proposal.escalation,
                    history=history,
                )

            diff_text = proposal.diff_text
            summary = self.verifier.verify(
                diff_text=diff_text,
                before_sources=proposal.before_sources or None,
                after_sources=proposal.after_sources or None,
                harness_root=harness_root,
                expected_manifest=expected_manifest,
                compile_fn=(lambda d=diff_text: compile_fn(d)) if compile_fn else None,
                static_audit_fn=(lambda d=diff_text: static_audit_fn(d)) if static_audit_fn else None,
                repro_fn=(lambda d=diff_text: repro_fn(d)) if repro_fn else None,
                holdout_fn=(lambda d=diff_text: holdout_fn(d)) if holdout_fn else None,
                campaign_metrics=metrics_fn(diff_text) if metrics_fn else None,
                repaired_targets=repaired_targets,
            )
            last_summary = summary

            violations: list[dict[str, Any]] = []
            for g in summary.gate_results:
                if not g.passed:
                    for v in g.violations:
                        violations.append({"gate": g.gate, "code": v.code, "path": v.path, "message": v.message})

            history.append(
                RepairAttemptRecord(
                    attempt=attempt,
                    verdict=summary.verdict,
                    rationale=proposal.rationale,
                    violations=violations,
                )
            )

            if summary.verdict == "APPROVED_FOR_PR":
                return RepairLoopResult(
                    ticket_id=ticket.ticket_id,
                    status="APPROVED_FOR_PR",
                    attempts_used=attempt,
                    final_diff=diff_text,
                    final_summary=summary,
                    history=history,
                )

            feedback.append({"attempt": attempt, "violations": violations})

        evidence = [json.dumps(h.violations, ensure_ascii=False) for h in history if h.violations] or [ticket.ticket_id]
        esc = EscalationProposal(
            ticket_id=ticket.ticket_id,
            reason_code="AMBIGUOUS_DESIGN_SPEC",
            explanation=f"Automated repair exhausted {self.max_attempts} attempts without passing all 6 gates.",
            evidence_refs=evidence,
        )
        esc_summary = self.verifier.verify(escalation=esc)
        return RepairLoopResult(
            ticket_id=ticket.ticket_id,
            status="ESCALATED_UNFIXABLE",
            attempts_used=self.max_attempts,
            final_summary=esc_summary or last_summary,
            escalation=esc,
            history=history,
        )
