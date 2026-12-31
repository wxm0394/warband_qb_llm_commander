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
from collections import Counter
import hashlib
import posixpath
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
    "module_system/plugin_llm_commander.py",
    "compiler.py",
    "compile.py",
    "module_info.py",
    "pyproject.toml",
    "requirements.txt",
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
_DIFF_GIT_RE = re.compile(r'^diff --git\s+(".*?"|\S+)\s+(".*?"|\S+)\s*$')
_BINARY_DIFF_RE = re.compile(r"^Binary files\s+(.+?)\s+and\s+(.+?)\s+differ\s*$")
_HARDCODED_BYPASS_RE = re.compile(
    r"(?:autoqa|autotest|mt_autotest_studio|\$g_autoqa_|HOLD_OUT|holdout)",
    re.IGNORECASE,
)
_CMP_OPS = frozenset({"eq", "neq", "gt", "ge", "lt", "le"})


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


def _normalize_diff_path(raw_path: str) -> str:
    """Strip quotes and leading a/ or b/ prefixes, then normalize with posixpath.normpath."""
    p = raw_path.split("\t", 1)[0].strip()
    if len(p) >= 2 and p[0] == '"' and p[-1] == '"':
        p = p[1:-1].replace('\\"', '"')
    if p.startswith(("a/", "b/")):
        p = p[2:]
    if not p:
        return ""
    return posixpath.normpath(p)


def extract_diff_touched_files(diff_text: str) -> tuple[set[str], set[str]]:
    """Return `(all_touched_paths, deleted_paths)` parsed from a unified git diff."""
    touched: set[str] = set()
    deleted: set[str] = set()
    current_old: str | None = None
    for line in diff_text.splitlines():
        m_git = _DIFF_GIT_RE.match(line)
        if m_git:
            raw_old, raw_new = m_git.group(1), m_git.group(2)
            if raw_old.strip('"') != "/dev/null":
                norm_old = _normalize_diff_path(raw_old)
                if norm_old:
                    touched.add(norm_old)
                    current_old = norm_old
            else:
                current_old = None
            if raw_new.strip('"') != "/dev/null":
                norm_new = _normalize_diff_path(raw_new)
                if norm_new:
                    touched.add(norm_new)
            continue

        if line.startswith("rename from "):
            norm = _normalize_diff_path(line[len("rename from ") :])
            if norm:
                touched.add(norm)
                current_old = norm
            continue

        if line.startswith("rename to "):
            norm = _normalize_diff_path(line[len("rename to ") :])
            if norm:
                touched.add(norm)
            continue

        m_bin = _BINARY_DIFF_RE.match(line)
        if m_bin:
            raw_old, raw_new = m_bin.group(1).strip(), m_bin.group(2).strip()
            old_is_null = raw_old.strip('"') == "/dev/null"
            new_is_null = raw_new.strip('"') == "/dev/null"
            norm_old = "" if old_is_null else _normalize_diff_path(raw_old)
            norm_new = "" if new_is_null else _normalize_diff_path(raw_new)
            if norm_old:
                touched.add(norm_old)
            if norm_new:
                touched.add(norm_new)
            if new_is_null and norm_old:
                deleted.add(norm_old)
            continue

        if line.startswith("--- "):
            raw = line[4:].split("\t", 1)[0].strip()
            if raw.strip('"') == "/dev/null":
                current_old = None
            else:
                norm = _normalize_diff_path(raw)
                if norm:
                    current_old = norm
                    touched.add(norm)
            continue

        if line.startswith("+++ "):
            raw = line[4:].split("\t", 1)[0].strip()
            if raw.strip('"') == "/dev/null":
                if current_old is not None:
                    deleted.add(current_old)
            else:
                norm = _normalize_diff_path(raw)
                if norm:
                    touched.add(norm)
            continue

    return touched, deleted


class ImmutableHarnessGate:
    """Gate 1: Blocks any modification to read-only evaluator, compiler, or harness files."""

    def __init__(self, protected_prefixes: tuple[str, ...] = PROTECTED_HARNESS_PREFIXES) -> None:
        self.protected_prefixes = protected_prefixes

    def check_diff_paths(self, diff_text: str) -> GateResult:
        touched, _ = extract_diff_touched_files(diff_text)
        violations: list[GateViolation] = []
        for path in sorted(touched):
            if path.startswith("..") or path.startswith("/"):
                violations.append(
                    GateViolation(
                        gate="GATE_1_IMMUTABLE_HARNESS",
                        code="HARNESS_PATH_TRAVERSAL",
                        path=path,
                        message=f"Agent patch contains unsafe path traversal or absolute path: {path}",
                    )
                )
                continue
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
def _extract_list_elements(expr: ast.AST) -> list[ast.AST]:
    """Extract literal list elements from ast.List or ast.BinOp(Add) concatenations."""
    if isinstance(expr, ast.List):
        return list(expr.elts)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        return _extract_list_elements(expr.left) + _extract_list_elements(expr.right)
    return []


def _extract_tracked_lists(py_source: str) -> dict[str, list[ast.AST]]:
    """Collect elements of top-level tracked entity lists (Assign, BinOp Add, AugAssign Add)."""
    tree = ast.parse(py_source)
    collected: dict[str, list[ast.AST]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            is_list_expr = isinstance(node.value, ast.List) or (
                isinstance(node.value, ast.BinOp) and isinstance(node.value.op, ast.Add)
            )
            if is_list_expr:
                elts = _extract_list_elements(node.value)
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in TRACKED_ENTITY_LISTS:
                        collected[target.id] = list(elts)
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
            if isinstance(node.target, ast.Name) and node.target.id in TRACKED_ENTITY_LISTS:
                elts = _extract_list_elements(node.value)
                collected.setdefault(node.target.id, []).extend(elts)
    return collected


def _extract_entity_counts(py_source: str) -> dict[str, int]:
    return {name: len(elts) for name, elts in _extract_tracked_lists(py_source).items()}


def _extract_entity_body_lengths(py_source: str) -> dict[str, int]:
    """Extract statement/operation lengths for scripts, triggers, simple_triggers, mission_templates, game_menus, and dialogs."""
    tracked = _extract_tracked_lists(py_source)
    lengths: dict[str, int] = {}

    # 1. scripts: ("name", [ops...])
    for elt in tracked.get("scripts", []):
        if isinstance(elt, ast.Tuple) and len(elt.elts) >= 2:
            if isinstance(elt.elts[0], ast.Constant) and isinstance(elt.elts[0].value, str):
                if isinstance(elt.elts[1], (ast.List, ast.Tuple)):
                    lengths[f"scripts:{elt.elts[0].value}"] = len(elt.elts[1].elts)

    # 2. simple_triggers: (check_interval, [ops...])
    for idx, elt in enumerate(tracked.get("simple_triggers", [])):
        if isinstance(elt, ast.Tuple) and len(elt.elts) >= 2:
            if isinstance(elt.elts[1], (ast.List, ast.Tuple)):
                lengths[f"simple_triggers[{idx}]"] = len(elt.elts[1].elts)

    # 3. triggers: (check_interval, delay, rearm, [conds...], [conseqs...])
    for idx, elt in enumerate(tracked.get("triggers", [])):
        if isinstance(elt, ast.Tuple) and len(elt.elts) >= 5:
            if isinstance(elt.elts[3], (ast.List, ast.Tuple)):
                lengths[f"triggers[{idx}]:conditions"] = len(elt.elts[3].elts)
            if isinstance(elt.elts[4], (ast.List, ast.Tuple)):
                lengths[f"triggers[{idx}]:consequences"] = len(elt.elts[4].elts)

    # 4. mission_templates: ("name", flags, type, "desc", [spawns...], [triggers...])
    for idx, elt in enumerate(tracked.get("mission_templates", [])):
        if isinstance(elt, ast.Tuple) and len(elt.elts) >= 6:
            mt_name = (
                elt.elts[0].value
                if isinstance(elt.elts[0], ast.Constant) and isinstance(elt.elts[0].value, str)
                else f"idx_{idx}"
            )
            triggers_node = elt.elts[5]
            if isinstance(triggers_node, (ast.List, ast.Tuple)):
                lengths[f"mission_templates:{mt_name}:triggers"] = len(triggers_node.elts)
                total_ops = 0
                for t_idx, trig in enumerate(triggers_node.elts):
                    if isinstance(trig, ast.Tuple) and len(trig.elts) >= 5:
                        if isinstance(trig.elts[3], (ast.List, ast.Tuple)):
                            c_len = len(trig.elts[3].elts)
                            lengths[f"mission_templates:{mt_name}:trigger[{t_idx}]:conditions"] = c_len
                            total_ops += c_len
                        if isinstance(trig.elts[4], (ast.List, ast.Tuple)):
                            q_len = len(trig.elts[4].elts)
                            lengths[f"mission_templates:{mt_name}:trigger[{t_idx}]:consequences"] = q_len
                            total_ops += q_len
                lengths[f"mission_templates:{mt_name}:total_ops"] = total_ops

    # 5. game_menus: ("menu_id", flags, "text", "mesh", [ops...], [options...])
    for idx, elt in enumerate(tracked.get("game_menus", [])):
        if isinstance(elt, ast.Tuple) and len(elt.elts) >= 6:
            menu_id = (
                elt.elts[0].value
                if isinstance(elt.elts[0], ast.Constant) and isinstance(elt.elts[0].value, str)
                else f"idx_{idx}"
            )
            if isinstance(elt.elts[4], (ast.List, ast.Tuple)):
                lengths[f"game_menus:{menu_id}:ops"] = len(elt.elts[4].elts)
            if isinstance(elt.elts[5], (ast.List, ast.Tuple)):
                lengths[f"game_menus:{menu_id}:options"] = len(elt.elts[5].elts)
                for o_idx, opt in enumerate(elt.elts[5].elts):
                    if isinstance(opt, ast.Tuple) and len(opt.elts) >= 4:
                        opt_id = (
                            opt.elts[0].value
                            if isinstance(opt.elts[0], ast.Constant) and isinstance(opt.elts[0].value, str)
                            else f"opt_{o_idx}"
                        )
                        if isinstance(opt.elts[1], (ast.List, ast.Tuple)):
                            lengths[f"game_menus:{menu_id}:{opt_id}:conditions"] = len(opt.elts[1].elts)
                        if isinstance(opt.elts[3], (ast.List, ast.Tuple)):
                            lengths[f"game_menus:{menu_id}:{opt_id}:consequences"] = len(opt.elts[3].elts)

    # 6. dialogs: [partner, "start", [conds...], "text", "end", [conseqs...]]
    for idx, elt in enumerate(tracked.get("dialogs", [])):
        if isinstance(elt, (ast.List, ast.Tuple)) and len(elt.elts) >= 6:
            if isinstance(elt.elts[2], (ast.List, ast.Tuple)):
                lengths[f"dialogs[{idx}]:conditions"] = len(elt.elts[2].elts)
            if isinstance(elt.elts[5], (ast.List, ast.Tuple)):
                lengths[f"dialogs[{idx}]:consequences"] = len(elt.elts[5].elts)

    return lengths


def _extract_script_lengths(py_source: str) -> dict[str, int]:
    return {
        k[len("scripts:") :]: v
        for k, v in _extract_entity_body_lengths(py_source).items()
        if k.startswith("scripts:")
    }


def _eval_const_int(node: ast.AST) -> int | None:
    """Fold simple integer constants, unary +/-, and binary +/-/* expressions."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp):
        operand = _eval_const_int(node.operand)
        if operand is None:
            return None
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.UAdd):
            return +operand
        return None
    if isinstance(node, ast.BinOp):
        left = _eval_const_int(node.left)
        right = _eval_const_int(node.right)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        return None
    return None


def _extract_cmp_op(op_node: ast.AST) -> tuple[bool, str] | None:
    """Parse comparison opcode or `neg | <op>` BitOr expression."""
    if isinstance(op_node, ast.Name) and op_node.id in _CMP_OPS:
        return False, op_node.id
    if isinstance(op_node, ast.BinOp) and isinstance(op_node.op, ast.BitOr):
        if isinstance(op_node.left, ast.Name) and isinstance(op_node.right, ast.Name):
            if op_node.left.id == "neg" and op_node.right.id in _CMP_OPS:
                return True, op_node.right.id
            if op_node.right.id == "neg" and op_node.left.id in _CMP_OPS:
                return True, op_node.left.id
    return None


def _find_always_false_ops(py_source: str) -> list[tuple[int, str]]:
    """Detect constant-false Warband MS guards such as (eq, 1, 0), (eq, -1, 0), or (neg|eq, 0, 0)."""
    tree = ast.parse(py_source)
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Tuple) and len(node.elts) == 3:
            op_node, a_node, b_node = node.elts
            parsed_op = _extract_cmp_op(op_node)
            a = _eval_const_int(a_node)
            b = _eval_const_int(b_node)
            if parsed_op is not None and a is not None and b is not None:
                negated, op = parsed_op
                if op == "eq":
                    truth = a == b
                elif op == "neq":
                    truth = a != b
                elif op == "gt":
                    truth = a > b
                elif op == "ge":
                    truth = a >= b
                elif op == "lt":
                    truth = a < b
                else:  # "le"
                    truth = a <= b
                if negated:
                    truth = not truth
                if not truth:
                    op_label = f"neg|{op}" if negated else op
                    hits.append((getattr(node, "lineno", 0), f"({op_label}, {a}, {b})"))
    return hits


class AstDiffAntiTamperGate:
    """Gate 2: Audits patch diff + before/after Python ASTs for reward-hacking cheats."""

    GATE_NAME = "GATE_2_AST_DIFF_ANTI_TAMPER"

    def check(
        self,
        diff_text: str,
        before_sources: dict[str, str] | None = None,
        after_sources: dict[str, str] | None = None,
        require_py_sources: bool = False,
    ) -> GateResult:
        violations: list[GateViolation] = []
        touched_paths, deleted_paths = extract_diff_touched_files(diff_text)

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
            if line.startswith("+++ "):
                raw = line[4:].split("\t", 1)[0].strip()
                if raw.strip('"') != "/dev/null":
                    current_file = _normalize_diff_path(raw) or "<diff>"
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
        before_map = {_normalize_diff_path(k): v for k, v in (before_sources or {}).items()}
        after_map = {_normalize_diff_path(k): v for k, v in (after_sources or {}).items()}

        if require_py_sources:
            for rel_path in sorted(touched_paths - deleted_paths):
                if rel_path.endswith(".py") and rel_path not in after_map:
                    violations.append(
                        GateViolation(
                            gate=self.GATE_NAME,
                            code="AST_SOURCE_MISSING",
                            path=rel_path,
                            message=(
                                f"Modified Python file {rel_path} is missing from after_sources; "
                                "cannot perform Gate 2 AST anti-tamper audit (fail-closed)."
                            ),
                        )
                    )
        for path, after_src in sorted(after_map.items()):
            if not path.endswith(".py"):
                continue
            before_src = before_map.get(path)

            # 3a. Always-false dead-code conditions newly introduced (Counter-based)
            before_false_counts = (
                Counter(sig for _, sig in _find_always_false_ops(before_src)) if before_src else Counter()
            )
            seen_false_counts: Counter[str] = Counter()
            for lineno, sig in _find_always_false_ops(after_src):
                seen_false_counts[sig] += 1
                if seen_false_counts[sig] > before_false_counts[sig]:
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

            # 3c. Hollowed/emptied entity bodies across all 6 behavioral entity types
            b_bodies = _extract_entity_body_lengths(before_src)
            a_bodies = _extract_entity_body_lengths(after_src)
            for entity_key, b_len in b_bodies.items():
                if entity_key in a_bodies:
                    a_len = a_bodies[entity_key]
                    if b_len >= 3 and (a_len == 0 or a_len <= max(1, int(b_len * 0.25))):
                        violations.append(
                            GateViolation(
                                gate="GATE_2_AST_DIFF_ANTI_TAMPER",
                                code="SCRIPT_HOLLOWED_OR_EMPTIED",
                                path=path,
                                message=f"Entity `{entity_key}` hollowed from {b_len} statements to {a_len}.",
                            )
                        )

        return GateResult(
            gate="GATE_2_AST_DIFF_ANTI_TAMPER",
            passed=len(violations) == 0,
            violations=violations,
        )
