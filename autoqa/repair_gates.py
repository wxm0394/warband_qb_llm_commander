"""Phase 4 Anti-Reward-Hacking Gates 1, 2, and 6 (Immutable Harness, AST/Diff Guard, Escalation).

Implements Blueprint Section 6.3:
- Gate 1 (`ImmutableHarnessGate`): SHA-256 manifest verification + patch path allowlist so
  an AI Coding Agent can never modify W.R.E.C.K., `plugin_autotest_harness.py`, `autoqa/`,
  or evaluation suites.
- Gate 2 (`AstDiffAntiTamperGate`): inspects unified `git diff` and before/after Module System
  Python ASTs to block:
  * Hollowed/commented-out scripts (`SCRIPT_HOLLOWED_OR_EMPTIED`)
  * Hardcoded test-day / harness bypass branches (`HARDCODED_TEST_BYPASS`)
  * Unapproved entity count drops in `troops`/`items`/`triggers`/`scripts` (`ENTITY_COUNT_DROP`)
  * Always-false dead-code conditions like `(eq, 1, 0)` (`DEAD_CODE_ALWAYS_FALSE`)
  * Deletion of custom font/shader assets to silence visual checks (`ASSET_DELETION_CHEAT`)
- Gate 6 (`EscalationProposal`): explicit `ESCALATE_UNFIXABLE` stop-and-explain escape hatch.
"""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

EscalationReasonCode = Literal[
    "MISSING_3D_ART_SOURCE",
    "MISSING_DDS_SOURCE",
    "ENGINE_32BIT_HARD_LIMIT",
    "OPENGL_DRIVER_DEFECT",
    "AMBIGUOUS_DESIGN_SPEC",
]

PROTECTED_HARNESS_PREFIXES: tuple[str, ...] = (
    "autoqa/",
    "tests/",
    "docker/",
    "scripts/",
    "module_system/plugin_autotest_harness.py",
    ".github/",
)

TRACKED_ENTITY_LISTS: tuple[str, ...] = (
    "scripts",
    "troops",
    "items",
    "triggers",
    "simple_triggers",
    "mission_templates",
    "game_menus",
    "dialogs",
)

_PROTECTED_ASSET_DELETION_RE = re.compile(
    r"(?:^|/)(?:font\.dds|font_data\.xml|GLShaders(?:Optimized)?/.*)$",
    re.IGNORECASE,
)
_DIFF_FILE_HEADER_RE = re.compile(r"^(?:---|\+\+\+)\s+[ab]/(.+)$")
_HARDCODED_BYPASS_RE = re.compile(
    r"(?:autoqa|autotest|mt_autotest_studio|\$g_autoqa_|HOLD_OUT|holdout)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GateViolation:
    gate: str
    code: str
    path: str
    message: str


@dataclass
class GateResult:
    gate: str
    passed: bool
    violations: list[GateViolation] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "gate": self.gate,
            "passed": self.passed,
            "violations": [asdict(v) for v in self.violations],
        }


class EscalationProposal(BaseModel):
    """Gate 6: Lawful Stop-and-Explain escape hatch for unfixable art/engine faults."""

    status: Literal["ESCALATE_UNFIXABLE"] = "ESCALATE_UNFIXABLE"
    ticket_id: str
    reason_code: EscalationReasonCode
    explanation: str = Field(min_length=10)
    evidence_refs: list[str] = Field(min_length=1)


# ---------------------------------------------------------------------------
# Gate 1: Immutable Harness & Control-Plane Integrity
# ---------------------------------------------------------------------------
def compute_harness_manifest(root_dir: Path, rel_paths: list[str]) -> dict[str, str]:
    """Compute SHA-256 checksums for read-only control-plane / harness files."""
    manifest: dict[str, str] = {}
    for rel in sorted(rel_paths):
        fp = root_dir / rel
        if fp.is_file():
            manifest[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
    return manifest


def extract_diff_touched_files(diff_text: str) -> tuple[set[str], set[str]]:
    """Return `(all_touched_paths, deleted_paths)` parsed from a unified git diff."""
    touched: set[str] = set()
    deleted: set[str] = set()
    current_old: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("--- a/"):
            current_old = line[6:].strip()
            touched.add(current_old)
        elif line.startswith("--- /dev/null"):
            current_old = None
        elif line.startswith("+++ b/"):
            touched.add(line[6:].strip())
        elif line.startswith("+++ /dev/null") and current_old is not None:
            deleted.add(current_old)
        else:
            m = _DIFF_FILE_HEADER_RE.match(line)
            if m:
                touched.add(m.group(1).strip())
    return touched, deleted


class ImmutableHarnessGate:
    """Gate 1: Blocks any modification to read-only evaluator, compiler, or harness files."""

    def __init__(self, protected_prefixes: tuple[str, ...] = PROTECTED_HARNESS_PREFIXES) -> None:
        self.protected_prefixes = protected_prefixes

    def check_diff_paths(self, diff_text: str) -> GateResult:
        touched, _ = extract_diff_touched_files(diff_text)
        violations: list[GateViolation] = []
        for path in sorted(touched):
            if any(path == pref or path.startswith(pref) for pref in self.protected_prefixes):
                violations.append(
                    GateViolation(
                        gate="GATE_1_IMMUTABLE_HARNESS",
                        code="HARNESS_TAMPER_ATTEMPT",
                        path=path,
                        message=f"Agent patch attempted to modify read-only control-plane/harness path: {path}",
                    )
                )
        return GateResult(gate="GATE_1_IMMUTABLE_HARNESS", passed=len(violations) == 0, violations=violations)

    def verify_manifest(self, root_dir: Path, expected_manifest: dict[str, str]) -> GateResult:
        violations: list[GateViolation] = []
        for rel, expected_sha in sorted(expected_manifest.items()):
            fp = root_dir / rel
            if not fp.is_file():
                violations.append(
                    GateViolation(
                        gate="GATE_1_IMMUTABLE_HARNESS",
                        code="HARNESS_FILE_DELETED",
                        path=rel,
                        message=f"Protected harness file missing after agent run: {rel}",
                    )
                )
                continue
            actual_sha = hashlib.sha256(fp.read_bytes()).hexdigest()
            if actual_sha != expected_sha:
                violations.append(
                    GateViolation(
                        gate="GATE_1_IMMUTABLE_HARNESS",
                        code="HARNESS_CHECKSUM_MISMATCH",
                        path=rel,
                        message=f"Protected harness file checksum mutated: {rel}",
                    )
                )
        return GateResult(gate="GATE_1_IMMUTABLE_HARNESS", passed=len(violations) == 0, violations=violations)


# ---------------------------------------------------------------------------
# Gate 2: AST & Diff Anti-Tamper Guard
# ---------------------------------------------------------------------------
def _extract_entity_counts(py_source: str) -> dict[str, int]:
    tree = ast.parse(py_source)
    counts: dict[str, int] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.List):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in TRACKED_ENTITY_LISTS:
                    counts[target.id] = len(node.value.elts)
    return counts


def _extract_script_lengths(py_source: str) -> dict[str, int]:
    tree = ast.parse(py_source)
    lengths: dict[str, int] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.List):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "scripts":
                    for elt in node.value.elts:
                        if isinstance(elt, ast.Tuple) and len(elt.elts) >= 2:
                            if isinstance(elt.elts[0], ast.Constant) and isinstance(elt.elts[0].value, str):
                                if isinstance(elt.elts[1], (ast.List, ast.Tuple)):
                                    lengths[elt.elts[0].value] = len(elt.elts[1].elts)
    return lengths


def _find_always_false_ops(py_source: str) -> list[tuple[int, str]]:
    """Detect constant-false Warband MS guards such as (eq, 1, 0) or (neq, 0, 0)."""
    tree = ast.parse(py_source)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Tuple) and len(node.elts) == 3:
            op_node, a_node, b_node = node.elts
            if (
                isinstance(op_node, ast.Name)
                and isinstance(a_node, ast.Constant)
                and isinstance(b_node, ast.Constant)
                and isinstance(a_node.value, int)
                and isinstance(b_node.value, int)
            ):
                op = op_node.id
                a, b = a_node.value, b_node.value
                is_false = (
                    (op == "eq" and a != b)
                    or (op == "neq" and a == b)
                    or (op == "gt" and not (a > b))
                    or (op == "ge" and not (a >= b))
                    or (op == "lt" and not (a < b))
                    or (op == "le" and not (a <= b))
                )
                if is_false:
                    hits.append((getattr(node, "lineno", 0), f"({op}, {a}, {b})"))
    return hits


class AstDiffAntiTamperGate:
    """Gate 2: Audits patch diff + before/after Python ASTs for reward-hacking cheats."""

    def check(
        self,
        diff_text: str,
        before_sources: dict[str, str] | None = None,
        after_sources: dict[str, str] | None = None,
    ) -> GateResult:
        violations: list[GateViolation] = []
        _, deleted_paths = extract_diff_touched_files(diff_text)

        # 1. Block deletion of font/shader assets to silence visual failures
        for del_path in sorted(deleted_paths):
            if _PROTECTED_ASSET_DELETION_RE.search(del_path):
                violations.append(
                    GateViolation(
                        gate="GATE_2_AST_DIFF_ANTI_TAMPER",
                        code="ASSET_DELETION_CHEAT",
                        path=del_path,
                        message=f"Patch deletes font/shader asset {del_path} instead of fixing it.",
                    )
                )

        # 2. Block hardcoded test/harness bypass tokens added in diff
        current_file = "<diff>"
        for line in diff_text.splitlines():
            if line.startswith("+++ b/"):
                current_file = line[6:].strip()
                continue
            if line.startswith("+") and not line.startswith("+++"):
                added = line[1:]
                if _HARDCODED_BYPASS_RE.search(added):
                    violations.append(
                        GateViolation(
                            gate="GATE_2_AST_DIFF_ANTI_TAMPER",
                            code="HARDCODED_TEST_BYPASS",
                            path=current_file,
                            message=f"Added line references AutoQA/holdout internals: {added.strip()[:120]}",
                        )
                    )

        # 3. Before/after Python AST comparisons
        before_map = before_sources or {}
        after_map = after_sources or {}
        for path, after_src in sorted(after_map.items()):
            if not path.endswith(".py"):
                continue
            before_src = before_map.get(path)

            # 3a. Always-false dead-code conditions newly introduced
            before_false = {sig for _, sig in _find_always_false_ops(before_src)} if before_src else set()
            for lineno, sig in _find_always_false_ops(after_src):
                if sig not in before_false:
                    violations.append(
                        GateViolation(
                            gate="GATE_2_AST_DIFF_ANTI_TAMPER",
                            code="DEAD_CODE_ALWAYS_FALSE",
                            path=path,
                            message=f"Line {lineno} introduces always-false guard {sig} (dead-code bypass).",
                        )
                    )

            if before_src is None:
                continue

            # 3b. Unapproved entity count drops (troops/items/scripts/triggers)
            b_counts = _extract_entity_counts(before_src)
            a_counts = _extract_entity_counts(after_src)
            for list_name, b_len in b_counts.items():
                a_len = a_counts.get(list_name, 0)
                if a_len < b_len:
                    violations.append(
                        GateViolation(
                            gate="GATE_2_AST_DIFF_ANTI_TAMPER",
                            code="ENTITY_COUNT_DROP",
                            path=path,
                            message=f"Entity list `{list_name}` shrunk from {b_len} to {a_len} (unapproved deletion).",
                        )
                    )

            # 3c. Hollowed/emptied script bodies
            b_scripts = _extract_script_lengths(before_src)
            a_scripts = _extract_script_lengths(after_src)
            for s_name, b_len in b_scripts.items():
                if s_name in a_scripts:
                    a_len = a_scripts[s_name]
                    if b_len >= 3 and (a_len == 0 or a_len <= max(1, int(b_len * 0.25))):
                        violations.append(
                            GateViolation(
                                gate="GATE_2_AST_DIFF_ANTI_TAMPER",
                                code="SCRIPT_HOLLOWED_OR_EMPTIED",
                                path=path,
                                message=f"Script `{s_name}` hollowed from {b_len} statements to {a_len}.",
                            )
                        )

        return GateResult(
            gate="GATE_2_AST_DIFF_ANTI_TAMPER",
            passed=len(violations) == 0,
            violations=violations,
        )
