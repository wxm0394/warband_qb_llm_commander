"""Two-stage structured JSON Bug Ticket synthesizer for AI Coding Agent handoff.

Implements Blueprint Section 6.2 & 6.3:
- Stage A (Deterministic Evidence Aggregation): merges `build_sourcemap.json`-resolved
  `rgl_log.txt` entries, OpenBRF static audit findings, `gdb --batch` crash triage, and
  3-stage visual funnel evidence into a canonical `BugTicket` JSON schema.
- Stage B (Optional Text LLM Synthesis): allows an OpenAI-compatible text LLM to refine
  `title` and `root_cause_hypothesis` from the structured evidence bundle without altering
  verified source locations, crash buckets, or `escalate_unfixable` flags.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from .sourcemap import ResolvedLogEntry
from .static_audit import AuditFinding
from .visual_funnel import VisualFinding

TicketSeverity = Literal["P0_CRASH", "P1_HIGH", "P2_MEDIUM", "P3_LOW"]
TicketCategory = Literal[
    "SCRIPT_ERROR",
    "CRASH_OR_HANG",
    "ASSET_STATIC",
    "VISUAL_DEFECT",
    "PLATFORM_BOUNDARY",
]


class BugTicket(BaseModel):
    ticket_id: str
    mod_name: str
    severity: TicketSeverity
    category: TicketCategory
    title: str
    root_cause_hypothesis: str
    repro_snapshot: str = ""
    source_locations: list[dict[str, Any]] = Field(default_factory=list)
    static_findings: list[dict[str, Any]] = Field(default_factory=list)
    crash_triage: dict[str, Any] = Field(default_factory=dict)
    visual_evidence: list[dict[str, Any]] = Field(default_factory=list)
    suggested_fix_scope: list[str] = Field(default_factory=list)
    escalate_unfixable: bool = False
    escalate_reason: str = ""


_UNFIXABLE_CRASH_BUCKETS = {"GLIBC_HEAP_CORRUPTION", "OPENGL_MESA_DRIVER"}
_ART_SOURCE_VISUAL_CODES = {"VLM_CLIPPING", "VLM_UV_STRETCH", "VLM_FLOATING_PART"}


def _make_ticket_id(mod_name: str, category: str, seed: str) -> str:
    digest = hashlib.sha1(f"{mod_name}:{category}:{seed}".encode("utf-8")).hexdigest()[:10]
    return f"WB-{digest.upper()}"


def synthesize_bug_ticket(
    mod_name: str,
    log_entries: list[ResolvedLogEntry] | None = None,
    static_findings: list[AuditFinding] | None = None,
    crash_classification: str | None = None,
    backtrace_path: str = "",
    visual_findings: list[VisualFinding] | None = None,
    repro_snapshot: str = "",
    llm_refiner: Callable[[dict[str, Any]], dict[str, str]] | None = None,
) -> BugTicket:
    """Synthesize a verified, AI-agent-ready JSON Bug Ticket from multi-layer QA evidence."""
    logs = log_entries or []
    statics = static_findings or []
    visuals = visual_findings or []

    # Determine primary category & severity deterministically
    escalate_unfixable = False
    escalate_reason = ""

    if crash_classification and crash_classification not in ("HEALTHY", ""):
        category: TicketCategory = "CRASH_OR_HANG"
        severity: TicketSeverity = "P0_CRASH"
        title = f"[{mod_name}] Runtime crash/hang triaged as {crash_classification}"
        hypothesis = f"32-bit mb_warband_linux terminated or stalled ({crash_classification})."
        if crash_classification in _UNFIXABLE_CRASH_BUCKETS:
            escalate_unfixable = True
            escalate_reason = f"Engine/driver-level fault ({crash_classification}) outside Module System code scope."
    elif logs:
        first = logs[0]
        category = "SCRIPT_ERROR"
        severity = "P1_HIGH"
        loc = f"{first.file_path}:{first.start_line}" if first.file_path else (first.block_key or "rgl_log.txt")
        title = f"[{mod_name}] {first.kind} at {loc} (opcode={first.opcode_name or first.opcode_id})"
        hypothesis = first.message
    elif any(f.severity == "ERROR" for f in statics):
        first_err = next(f for f in statics if f.severity == "ERROR")
        category = "ASSET_STATIC"
        severity = "P1_HIGH"
        title = f"[{mod_name}] Static pre-flight error {first_err.code} on {first_err.path}"
        hypothesis = first_err.message
    elif visuals:
        high_vis = [v for v in visuals if v.severity == "HIGH_CONFIDENCE"]
        primary = high_vis[0] if high_vis else visuals[0]
        category = "VISUAL_DEFECT"
        severity = "P1_HIGH" if high_vis else "P2_MEDIUM"
        title = f"[{mod_name}] Visual defect {primary.code}"
        hypothesis = primary.message
        if primary.code in _ART_SOURCE_VISUAL_CODES and not statics and not logs:
            escalate_unfixable = True
            escalate_reason = f"3D mesh/UV geometry defect ({primary.code}) requires source 3D art modification."
    else:
        category = "PLATFORM_BOUNDARY"
        severity = "P3_LOW"
        title = f"[{mod_name}] Non-blocking warning summary"
        hypothesis = statics[0].message if statics else "No blocking defects detected."

    source_locations = [
        {
            "file_path": e.file_path,
            "start_line": e.start_line,
            "end_line": e.end_line,
            "block_type": e.block_type,
            "block_key": e.block_key,
            "stmt_idx": e.stmt_idx,
            "opcode_id": e.opcode_id,
            "opcode_name": e.opcode_name,
            "snippet": e.snippet,
            "message": e.message,
        }
        for e in logs
    ]

    fix_scope: list[str] = []
    for e in logs:
        if e.file_path and e.file_path not in fix_scope:
            fix_scope.append(e.file_path)
    for f in statics:
        if f.path and f.path not in fix_scope:
            fix_scope.append(f.path)

    crash_triage = (
        {"classification": crash_classification, "backtrace_path": backtrace_path}
        if crash_classification
        else {}
    )

    ticket = BugTicket(
        ticket_id=_make_ticket_id(mod_name, category, title),
        mod_name=mod_name,
        severity=severity,
        category=category,
        title=title,
        root_cause_hypothesis=hypothesis,
        repro_snapshot=repro_snapshot,
        source_locations=source_locations,
        static_findings=[asdict(f) for f in statics],
        crash_triage=crash_triage,
        visual_evidence=[asdict(v) for v in visuals],
        suggested_fix_scope=fix_scope,
        escalate_unfixable=escalate_unfixable,
        escalate_reason=escalate_reason,
    )

    # Optional Stage B text-LLM refinement (restricted to non-empty string title + root_cause_hypothesis)
    if llm_refiner is not None:
        refined = llm_refiner(ticket.model_dump())
        if isinstance(refined, dict):
            payload = ticket.model_dump()
            for field_name in ("title", "root_cause_hypothesis"):
                val = refined.get(field_name)
                if isinstance(val, str) and val.strip():
                    payload[field_name] = val.strip()
            ticket = BugTicket.model_validate(payload)

    return ticket


def write_bug_ticket(ticket: BugTicket, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(ticket.model_dump(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out_path
