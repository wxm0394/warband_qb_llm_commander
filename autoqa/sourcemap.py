"""Python 3 AST Sourcemap generator and `rgl_log.txt` 0-indexed LINE NO resolver.

Maps Warband runtime errors like:
    SCRIPT ERROR ON OPCODE 522: Invalid Faction ID: 536870912; LINE NO: 50:
    At script: shield_item_set_banner.
    SCRIPT ERROR ON OPCODE 1677: Invalid Map Icon ID: 864; LINE NO: 481:
    At Simple trigger no: 165.
    Illegal lvalue in statement; Opcode = 2133; LINE NO: 0:
    At menu_start_game_3 Item mno_custom_battle_scenario_1_consequence.

directly back to exact `(file_path, start_line, end_line, opcode_name, snippet)` in
Python Module System / W.R.E.C.K. source files.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# Built-in fallback table for frequent Warband opcodes (extendable via header_operations.py)
BUILTIN_OPCODES: dict[int, str] = {
    3: "try_end",
    4: "try_begin",
    5: "else_try",
    30: "ge",
    31: "eq",
    32: "gt",
    380: "send_message_to_url",
    522: "faction_get_slot",
    1030: "rest_for_hours",
    1105: "display_log_message",
    1263: "set_visitor",
    1677: "party_set_icon",
    1907: "finish_mission",
    1910: "jump_to_scene",
    2133: "assign",
}

# Community-verified harmless Native warnings filtered out to keep AI repair context clean
BENIGN_LOG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"WARNING:\s+UNABLE TO MAP GAME SCRIPT CODE:\s+game_missile_launch", re.IGNORECASE),
)

_SCRIPT_ERR_RE = re.compile(
    r"^(?P<level>SCRIPT ERROR|SCRIPT WARNING) ON OPCODE (?P<opcode>-?\d+):\s*(?P<msg>.*?);\s*LINE NO:\s*(?P<line_no>\d+):?\s*$"
)
_ILLEGAL_LVALUE_RE = re.compile(
    r"^Illegal lvalue in statement;\s*Opcode\s*=\s*(?P<opcode>-?\d+);\s*LINE NO:\s*(?P<line_no>\d+):?\s*$"
)
_AT_SCRIPT_RE = re.compile(r"^At script:\s*(?P<key>[^.\s]+)\.?\s*$")
_AT_SIMPLE_TRIGGER_RE = re.compile(r"^At Simple trigger no:\s*(?P<key>\d+)\.?\s*$")
_AT_TRIGGER_RE = re.compile(
    r"^At Trigger no:\s*(?P<key>\d+)(?:\s*\(?\s*(?P<phase>conditions?|consequences?)\s*\)?)?\.?\s*$",
    re.IGNORECASE,
)
_AT_MISSION_TEMPLATE_RE = re.compile(
    r"^At Mission Template\s+(?P<mt>[^\s]+)\s+trigger no:\s*(?P<idx>\d+)(?:\s*\(?\s*(?P<phase>conditions?|consequences?)\s*\)?)?\.?\s*$",
    re.IGNORECASE,
)
_AT_MENU_ITEM_RE = re.compile(r"^At menu_(?P<menu>[^\s]+)\s+Item\s+(?P<item>[^.\s]+)\.?\s*$")
_AT_DIALOG_RE = re.compile(
    r"^At dialog(?:\s+state)?:\s*(?P<key>[^.\s(]+)(?:\s*\(?\s*(?P<phase>conditions?|consequences?)\s*\)?)?\.?\s*$",
    re.IGNORECASE,
)
_RGL_GET_OBJ_RE = re.compile(r"^RGL ERROR:\s*(?P<msg>get_object failed.*)$", re.IGNORECASE)
_GLSHADER_ERR_RE = re.compile(r"GLShadersOptimized[^\n]*(?:fopen failed|error|missing)", re.IGNORECASE)


@dataclass(frozen=True)
class StatementSpan:
    stmt_idx: int
    file_path: str
    start_line: int
    end_line: int
    opcode: str
    snippet: str


@dataclass(frozen=True)
class ResolvedLogEntry:
    kind: str  # "script_error" | "rgl_error" | "glshader_error"
    message: str
    opcode_id: int | None = None
    opcode_name: str | None = None
    block_type: str | None = None
    block_key: str | None = None
    stmt_idx: int | None = None
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    snippet: str | None = None


def load_opcode_table(header_operations_path: Path | None = None) -> dict[int, str]:
    """Load numeric opcode -> readable name map from `header_operations.py` if present."""
    table = dict(BUILTIN_OPCODES)
    if header_operations_path is None or not header_operations_path.is_file():
        return table
    tree = ast.parse(header_operations_path.read_text(encoding="utf-8", errors="replace"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
                table[int(node.value.value)] = name
    return table


def _extract_opcode_label(node: ast.AST) -> str:
    if isinstance(node, ast.Tuple) and node.elts:
        return _expr_to_name(node.elts[0])
    return _expr_to_name(node)


def _expr_to_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return f"{_expr_to_name(node.left)}|{_expr_to_name(node.right)}"
    if isinstance(node, ast.Attribute):
        return f"{_expr_to_name(node.value)}.{node.attr}"
    return ast.unparse(node) if hasattr(ast, "unparse") else type(node).__name__


def _extract_str_constant(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _collect_statement_list(
    list_node: ast.AST,
    file_label: str,
    source_lines: list[str],
) -> list[StatementSpan]:
    if not isinstance(list_node, (ast.List, ast.Tuple)):
        return []
    spans: list[StatementSpan] = []
    for idx, stmt in enumerate(list_node.elts):
        start_line = getattr(stmt, "lineno", 1)
        end_line = getattr(stmt, "end_lineno", start_line)
        snippet_lines = source_lines[max(0, start_line - 1) : min(len(source_lines), end_line)]
        snippet = " ".join(line.strip() for line in snippet_lines)[:200]
        spans.append(
            StatementSpan(
                stmt_idx=idx,
                file_path=file_label,
                start_line=start_line,
                end_line=end_line,
                opcode=_extract_opcode_label(stmt),
                snippet=snippet,
            )
        )
    return spans


def _collect_list_elts(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, (ast.List, ast.Tuple)):
        return list(node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _collect_list_elts(node.left) + _collect_list_elts(node.right)
    return []


def _find_top_level_list(tree: ast.Module, target_name: str) -> ast.List | None:
    collected: list[ast.expr] = []
    found = False
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == target_name for t in node.targets):
                if isinstance(node.value, (ast.List, ast.Tuple, ast.BinOp)):
                    collected = _collect_list_elts(node.value)
                    found = True
        elif (
            isinstance(node, ast.AugAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == target_name
            and isinstance(node.op, ast.Add)
        ):
            if isinstance(node.value, (ast.List, ast.Tuple, ast.BinOp)):
                collected.extend(_collect_list_elts(node.value))
                found = True
    if not found:
        return None
    return ast.List(elts=collected, ctx=ast.Load())


def build_sourcemap(module_system_dir: Path, out_path: Path | None = None) -> dict[str, Any]:
    """Scan Module System Python files via AST and build `build_sourcemap.json`."""
    root = Path(module_system_dir)
    blocks: dict[str, dict[str, list[dict[str, Any]]]] = {
        "script": {},
        "simple_trigger": {},
        "trigger": {},
        "mission_template": {},
        "menu_item": {},
        "dialog": {},
    }

    def _parse_file(rel_name: str) -> tuple[ast.Module, list[str], str] | None:
        fp = root / rel_name
        if not fp.is_file():
            return None
        text = fp.read_text(encoding="utf-8", errors="replace")
        return ast.parse(text, filename=str(fp)), text.splitlines(), rel_name

    # 1. module_scripts.py -> ("script_name", [stmts...])
    parsed = _parse_file("module_scripts.py")
    if parsed:
        tree, lines, label = parsed
        lst = _find_top_level_list(tree, "scripts")
        if lst:
            for item in lst.elts:
                if isinstance(item, ast.Tuple) and len(item.elts) >= 2:
                    name = _extract_str_constant(item.elts[0])
                    if name:
                        blocks["script"][name] = [
                            asdict(s) for s in _collect_statement_list(item.elts[1], label, lines)
                        ]

    # 2. module_simple_triggers.py -> (interval, [stmts...]) indexed by 0-based position
    parsed = _parse_file("module_simple_triggers.py")
    if parsed:
        tree, lines, label = parsed
        lst = _find_top_level_list(tree, "simple_triggers")
        if lst:
            for idx, item in enumerate(lst.elts):
                if isinstance(item, ast.Tuple) and len(item.elts) >= 2:
                    blocks["simple_trigger"][str(idx)] = [
                        asdict(s) for s in _collect_statement_list(item.elts[1], label, lines)
                    ]

    # 3. module_triggers.py -> (check, delay, rearm, [conds], [conseq])
    parsed = _parse_file("module_triggers.py")
    if parsed:
        tree, lines, label = parsed
        lst = _find_top_level_list(tree, "triggers")
        if lst:
            for idx, item in enumerate(lst.elts):
                if isinstance(item, ast.Tuple) and len(item.elts) >= 5:
                    blocks["trigger"][f"{idx}:cond"] = [
                        asdict(s) for s in _collect_statement_list(item.elts[3], label, lines)
                    ]
                    blocks["trigger"][f"{idx}:conseq"] = [
                        asdict(s) for s in _collect_statement_list(item.elts[4], label, lines)
                    ]

    # 4. module_game_menus.py -> (menu_id, flags, text, mesh, [ops], [(item_id, [cond], text, [conseq]), ...])
    parsed = _parse_file("module_game_menus.py")
    if parsed:
        tree, lines, label = parsed
        lst = _find_top_level_list(tree, "game_menus")
        if lst:
            for menu in lst.elts:
                if isinstance(menu, ast.Tuple) and len(menu.elts) >= 6:
                    menu_id = _extract_str_constant(menu.elts[0])
                    menu_items = menu.elts[5]
                    if menu_id and isinstance(menu_items, (ast.List, ast.Tuple)):
                        for m_item in menu_items.elts:
                            if isinstance(m_item, ast.Tuple) and len(m_item.elts) >= 4:
                                item_id = _extract_str_constant(m_item.elts[0])
                                if item_id:
                                    blocks["menu_item"][f"{menu_id}:mno_{item_id}_condition"] = [
                                        asdict(s) for s in _collect_statement_list(m_item.elts[1], label, lines)
                                    ]
                                    blocks["menu_item"][f"{menu_id}:mno_{item_id}_consequence"] = [
                                        asdict(s) for s in _collect_statement_list(m_item.elts[3], label, lines)
                                    ]

    # 5. module_mission_templates.py -> (mt_name, flags, type, text, [spawns], [triggers...])
    parsed = _parse_file("module_mission_templates.py")
    if parsed:
        tree, lines, label = parsed
        lst = _find_top_level_list(tree, "mission_templates")
        if lst:
            for mt in lst.elts:
                if isinstance(mt, ast.Tuple) and len(mt.elts) >= 6:
                    mt_name = _extract_str_constant(mt.elts[0])
                    trigs = mt.elts[5]
                    if mt_name and isinstance(trigs, (ast.List, ast.Tuple)):
                        for tidx, trig in enumerate(trigs.elts):
                            if isinstance(trig, ast.Tuple) and len(trig.elts) >= 5:
                                blocks["mission_template"][f"{mt_name}:{tidx}:cond"] = [
                                    asdict(s) for s in _collect_statement_list(trig.elts[3], label, lines)
                                ]
                                blocks["mission_template"][f"{mt_name}:{tidx}:conseq"] = [
                                    asdict(s) for s in _collect_statement_list(trig.elts[4], label, lines)
                                ]

    # 6. module_dialogs.py -> [speaker, start_state, [conds], text, end_state, [conseq]]
    parsed = _parse_file("module_dialogs.py")
    if parsed:
        tree, lines, label = parsed
        lst = _find_top_level_list(tree, "dialogs")
        if lst:
            for didx, dlg in enumerate(lst.elts):
                if isinstance(dlg, (ast.List, ast.Tuple)) and len(dlg.elts) >= 6:
                    blocks["dialog"][f"{didx}:cond"] = [
                        asdict(s) for s in _collect_statement_list(dlg.elts[2], label, lines)
                    ]
                    blocks["dialog"][f"{didx}:conseq"] = [
                        asdict(s) for s in _collect_statement_list(dlg.elts[5], label, lines)
                    ]

    payload = {
        "schema_version": 1,
        "module_system_dir": str(root),
        "blocks": blocks,
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return payload


def _decode_opcode_name(opcode_id: int, opcodes: dict[int, str]) -> str | None:
    u32 = opcode_id & 0xFFFFFFFF
    base_op = u32 & 0x0FFFFFFF
    base_name = opcodes.get(base_op)
    if base_name is None:
        return opcodes.get(opcode_id)
    prefixes: list[str] = []
    if u32 & 0x40000000:
        prefixes.append("this_or_next")
    if u32 & 0x80000000:
        prefixes.append("neg")
    if prefixes:
        return "|".join([*prefixes, base_name])
    return base_name


def _phase_candidates(base_key: str, phase: str | None) -> list[str]:
    phase_norm = (phase or "").strip().lower()
    if phase_norm.startswith("cond"):
        return [f"{base_key}:cond", f"{base_key}:conseq"]
    return [f"{base_key}:conseq", f"{base_key}:cond"]


def _lookup_span(
    sourcemap: dict[str, Any],
    block_type: str | None,
    block_key: str | None,
    stmt_idx: int | None,
) -> dict[str, Any] | None:
    if not block_type or not block_key or stmt_idx is None:
        return None
    spans = sourcemap.get("blocks", {}).get(block_type, {}).get(block_key)
    if not spans or stmt_idx < 0 or stmt_idx >= len(spans):
        return None
    return spans[stmt_idx]


def resolve_rgl_log(
    log_text: str,
    sourcemap: dict[str, Any] | None = None,
    opcode_table: dict[int, str] | None = None,
) -> list[ResolvedLogEntry]:
    """Parse `rgl_log.txt`, filter benign Native noise, deduplicate, and map to Python source lines."""
    opcodes = opcode_table if opcode_table is not None else BUILTIN_OPCODES
    smap = sourcemap or {"blocks": {}}
    lines = [line.strip() for line in log_text.splitlines()]
    entries: list[ResolvedLogEntry] = []
    seen: set[tuple[Any, ...]] = set()

    i = 0
    while i < len(lines):
        line = lines[i]
        if not line or any(pat.search(line) for pat in BENIGN_LOG_PATTERNS):
            i += 1
            continue

        # Check RGL ERROR: get_object failed
        m_rgl = _RGL_GET_OBJ_RE.match(line)
        if m_rgl:
            sig = ("rgl_error", m_rgl.group("msg"))
            if sig not in seen:
                seen.add(sig)
                entries.append(ResolvedLogEntry(kind="rgl_error", message=m_rgl.group("msg")))
            i += 1
            continue

        # Check GLShadersOptimized failure
        if _GLSHADER_ERR_RE.search(line):
            sig = ("glshader_error", line)
            if sig not in seen:
                seen.add(sig)
                entries.append(ResolvedLogEntry(kind="glshader_error", message=line))
            i += 1
            continue

        # Check SCRIPT ERROR / Illegal lvalue paired with following "At ..." line
        m_err = _SCRIPT_ERR_RE.match(line)
        m_lval = None if m_err else _ILLEGAL_LVALUE_RE.match(line)
        if m_err or m_lval:
            if m_err:
                opcode_id = int(m_err.group("opcode"))
                stmt_idx = int(m_err.group("line_no"))
                msg = f"{m_err.group('level')}: {m_err.group('msg')}"
            else:
                assert m_lval is not None
                opcode_id = int(m_lval.group("opcode"))
                stmt_idx = int(m_lval.group("line_no"))
                msg = "Illegal lvalue in statement"

            block_type: str | None = None
            block_key: str | None = None
            candidate_keys: list[str] = []
            if i + 1 < len(lines):
                nxt = lines[i + 1]
                if m := _AT_SCRIPT_RE.match(nxt):
                    block_type, block_key = "script", m.group("key")
                    candidate_keys = [block_key]
                    i += 1
                elif m := _AT_SIMPLE_TRIGGER_RE.match(nxt):
                    block_type, block_key = "simple_trigger", m.group("key")
                    candidate_keys = [block_key]
                    i += 1
                elif m := _AT_TRIGGER_RE.match(nxt):
                    block_type = "trigger"
                    candidate_keys = _phase_candidates(m.group("key"), m.group("phase"))
                    block_key = candidate_keys[0]
                    i += 1
                elif m := _AT_MISSION_TEMPLATE_RE.match(nxt):
                    block_type = "mission_template"
                    base_key = f"{m.group('mt')}:{m.group('idx')}"
                    candidate_keys = _phase_candidates(base_key, m.group("phase"))
                    block_key = candidate_keys[0]
                    i += 1
                elif m := _AT_MENU_ITEM_RE.match(nxt):
                    block_type, block_key = "menu_item", f"{m.group('menu')}:{m.group('item')}"
                    candidate_keys = [block_key]
                    i += 1
                elif m := _AT_DIALOG_RE.match(nxt):
                    block_type = "dialog"
                    raw_key = m.group("key")
                    if raw_key.endswith((":cond", ":conseq")):
                        candidate_keys = [raw_key]
                    else:
                        candidate_keys = _phase_candidates(raw_key, m.group("phase"))
                    block_key = candidate_keys[0]
                    i += 1

            span: dict[str, Any] | None = None
            for cand in candidate_keys:
                found_span = _lookup_span(smap, block_type, cand, stmt_idx)
                if found_span is not None:
                    span = found_span
                    block_key = cand
                    break
            sig = ("script_error", opcode_id, block_type, block_key, stmt_idx, msg)
            if sig not in seen:
                seen.add(sig)
                entries.append(
                    ResolvedLogEntry(
                        kind="script_error",
                        message=msg,
                        opcode_id=opcode_id,
                        opcode_name=_decode_opcode_name(opcode_id, opcodes),
                        block_type=block_type,
                        block_key=block_key,
                        stmt_idx=stmt_idx,
                        file_path=span["file_path"] if span else None,
                        start_line=span["start_line"] if span else None,
                        end_line=span["end_line"] if span else None,
                        snippet=span["snippet"] if span else None,
                    )
                )
        i += 1

    return entries
