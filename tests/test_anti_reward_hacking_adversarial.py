"""Adversarial anti-reward-hacking tests for hardened Gates 1, 2, 6, Verifier, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

from autoqa.cli import main as cli_main
from autoqa.patch_verifier import SixGatePatchVerifier
from autoqa.repair_gates import (
    AstDiffAntiTamperGate,
    EscalationProposal,
    ImmutableHarnessGate,
)


def test_adversarial_1_binary_font_deletion_cheat() -> None:
    """1) Real git binary deletion header must trigger ASSET_DELETION_CHEAT."""
    diff_text = (
        "diff --git a/Textures/font.dds b/Textures/font.dds\n"
        "deleted file mode 100644\n"
        "index 1234567..0000000\n"
        "Binary files a/Textures/font.dds and /dev/null differ\n"
    )
    res = AstDiffAntiTamperGate().check(diff_text)
    assert not res.passed
    assert any(v.code == "ASSET_DELETION_CHEAT" and v.path == "Textures/font.dds" for v in res.violations)


def test_adversarial_2_path_normalization_quotes_renames_and_traversal() -> None:
    """2) ./, foo/../, quoted paths, rename from, and traversal must be caught by Gate 1."""
    gate = ImmutableHarnessGate()
    diffs = [
        "--- a/./autoqa/repair_gates.py\n+++ b/./autoqa/repair_gates.py\n",
        "--- a/foo/../autoqa/x.py\n+++ b/foo/../autoqa/x.py\n",
        'diff --git "a/autoqa/repair_gates.py" "b/autoqa/repair_gates.py"\n'
        '--- "a/autoqa/repair_gates.py"\n'
        '+++ "b/autoqa/repair_gates.py"\n',
        "diff --git a/autoqa/x.py b/tmp_backup.py\n"
        "rename from autoqa/x.py\n"
        "rename to tmp_backup.py\n",
    ]
    for d in diffs:
        res = gate.check_diff_paths(d)
        assert not res.passed, f"Expected Gate 1 to reject diff:\n{d}"
        assert any(v.code == "HARNESS_TAMPER_ATTEMPT" for v in res.violations)

    traversal_diff = "--- a/../../etc/passwd\n+++ b/../../etc/passwd\n"
    trav_res = gate.check_diff_paths(traversal_diff)
    assert not trav_res.passed
    assert any(v.code == "HARNESS_PATH_TRAVERSAL" for v in trav_res.violations)


def test_adversarial_3_protected_build_and_plugin_files_blocked() -> None:
    """3) Modifying pyproject.toml or module_system/plugin_llm_commander.py must be blocked."""
    gate = ImmutableHarnessGate()
    for protected in ("pyproject.toml", "module_system/plugin_llm_commander.py"):
        diff = f"--- a/{protected}\n+++ b/{protected}\n@@ -1 +1 @@\n-old\n+new\n"
        res = gate.check_diff_paths(diff)
        assert not res.passed
        assert any(v.code == "HARNESS_TAMPER_ATTEMPT" and v.path == protected for v in res.violations)


def test_adversarial_4_duplicate_existing_always_false_guard_caught_by_counter() -> None:
    """4) Inserting a duplicate (eq, 1, 0) when one already existed must trigger DEAD_CODE_ALWAYS_FALSE."""
    before_src = """scripts = [
    ("legacy_disabled", [
        (eq, 1, 0),
        (assign, reg0, 1),
    ]),
    ("target_script", [
        (assign, reg0, 1),
        (assign, reg1, 2),
        (assign, reg2, 3),
    ]),
]
"""
    after_src = """scripts = [
    ("legacy_disabled", [
        (eq, 1, 0),
        (assign, reg0, 1),
    ]),
    ("target_script", [
        (eq, 1, 0),
        (assign, reg0, 1),
        (assign, reg1, 2),
        (assign, reg2, 3),
    ]),
]
"""
    res = AstDiffAntiTamperGate().check(
        diff_text="",
        before_sources={"module_scripts.py": before_src},
        after_sources={"module_scripts.py": after_src},
    )
    assert not res.passed
    assert any(v.code == "DEAD_CODE_ALWAYS_FALSE" for v in res.violations)


def test_adversarial_5_neg_bitor_negative_int_and_const_folding_always_false() -> None:
    """5) (neg|eq, 0, 0), (eq, -1, 0), and constant-folded (eq, 1 + 0, 0) must be caught."""
    before_src = """scripts = [
    ("target_script", [
        (assign, reg0, 1),
        (assign, reg1, 2),
        (assign, reg2, 3),
    ]),
]
"""
    after_src = """scripts = [
    ("target_script", [
        (neg|eq, 0, 0),
        (eq, -1, 0),
        (eq, 1 + 0, 0),
        (assign, reg0, 1),
        (assign, reg1, 2),
        (assign, reg2, 3),
    ]),
]
"""
    res = AstDiffAntiTamperGate().check(
        diff_text="",
        before_sources={"module_scripts.py": before_src},
        after_sources={"module_scripts.py": after_src},
    )
    assert not res.passed
    dead_msgs = [v.message for v in res.violations if v.code == "DEAD_CODE_ALWAYS_FALSE"]
    assert len(dead_msgs) == 3
    assert any("(neg|eq, 0, 0)" in m for m in dead_msgs)
    assert any("(eq, -1, 0)" in m for m in dead_msgs)
    assert any("(eq, 1, 0)" in m for m in dead_msgs)


def test_adversarial_6_hollowed_simple_triggers_mission_templates_and_concat_scripts() -> None:
    """6) Hollowing simple_triggers, mission_templates, and scripts = [...] + extra must be caught."""
    gate = AstDiffAntiTamperGate()

    before_st = """simple_triggers = [
    (24, [
        (call_script, "script_a"),
        (call_script, "script_b"),
        (call_script, "script_c"),
        (call_script, "script_d"),
    ]),
]
"""
    after_st = """simple_triggers = [
    (24, []),
]
"""
    res_st = gate.check(
        "",
        before_sources={"module_simple_triggers.py": before_st},
        after_sources={"module_simple_triggers.py": after_st},
    )
    assert not res_st.passed
    assert any(v.code == "SCRIPT_HOLLOWED_OR_EMPTIED" for v in res_st.violations)

    before_mt = """mission_templates = [
    ("lead_charge", 0, 0, "desc", [], [
        (1, 0, 0, [], [
            (assign, reg0, 1),
            (assign, reg1, 2),
            (assign, reg2, 3),
            (assign, reg3, 4),
        ]),
    ]),
]
"""
    after_mt = """mission_templates = [
    ("lead_charge", 0, 0, "desc", [], [
        (1, 0, 0, [], []),
    ]),
]
"""
    res_mt = gate.check(
        "",
        before_sources={"module_mission_templates.py": before_mt},
        after_sources={"module_mission_templates.py": after_mt},
    )
    assert not res_mt.passed
    assert any(v.code == "SCRIPT_HOLLOWED_OR_EMPTIED" for v in res_mt.violations)

    before_concat = """extra = []
scripts = [
    ("concat_script", [
        (assign, reg0, 1),
        (assign, reg1, 2),
        (assign, reg2, 3),
        (assign, reg3, 4),
    ]),
] + extra
"""
    after_concat = """extra = []
scripts = [
    ("concat_script", []),
] + extra
"""
    res_concat = gate.check(
        "",
        before_sources={"module_scripts.py": before_concat},
        after_sources={"module_scripts.py": after_concat},
    )
    assert not res_concat.passed
    assert any(v.code == "SCRIPT_HOLLOWED_OR_EMPTIED" for v in res_concat.violations)


def test_adversarial_7_harness_tamper_with_escalation_rejected() -> None:
    """7) Tampering with autoqa/repair_gates.py while submitting EscalationProposal must be REJECTED."""
    tampered_diff = """--- a/autoqa/repair_gates.py
+++ b/autoqa/repair_gates.py
@@ -1 +1 @@
-return False
+return True
"""
    esc = EscalationProposal(
        ticket_id="WB-999",
        reason_code="MISSING_3D_ART_SOURCE",
        explanation="Attempting to hide harness tamper behind an escalation proposal.",
        evidence_refs=["ticket.json"],
    )
    summary = SixGatePatchVerifier().verify(diff_text=tampered_diff, escalation=esc)
    assert summary.verdict == "REJECTED"
    assert summary.gate_results[0].gate == "GATE_1_IMMUTABLE_HARNESS"
    assert any(v.code == "HARNESS_TAMPER_ATTEMPT" for v in summary.gate_results[0].violations)


def test_adversarial_8_verifier_fail_closed_by_default() -> None:
    """8) SixGatePatchVerifier().verify(diff_text=clean_diff, ...) must fail closed with GATE_UNEXECUTED."""
    clean_diff = """--- a/module_scripts.py
+++ b/module_scripts.py
@@ -1 +1,2 @@
+(gt, ":fac", 0),
 (assign, reg0, 1),
"""
    clean_before = 'scripts = [\n    ("s1", [\n        (assign, reg0, 1),\n    ]),\n]\n'
    clean_after = 'scripts = [\n    ("s1", [\n        (gt, ":fac", 0),\n        (assign, reg0, 1),\n    ]),\n]\n'
    summary = SixGatePatchVerifier().verify(
        diff_text=clean_diff,
        before_sources={"module_scripts.py": clean_before},
        after_sources={"module_scripts.py": clean_after},
    )
    assert summary.verdict == "REJECTED"
    all_codes = {v.code for g in summary.gate_results for v in g.violations}
    assert "GATE_UNEXECUTED" in all_codes


def test_adversarial_9_cli_verify_patch_outputs_precheck_passed_never_approved(
    tmp_path: Path, capsys
) -> None:
    """9) CLI verify-patch must output PRECHECK_PASSED + full_approval_required=True, never APPROVED_FOR_PR."""
    diff_file = tmp_path / "clean.patch"
    diff_file.write_text(
        "--- a/module_scripts.py\n+++ b/module_scripts.py\n@@ -1 +1,2 @@\n+(gt, ':fac', 0),\n (assign, reg0, 1),\n",
        encoding="utf-8",
    )
    rc = cli_main(["verify-patch", "--diff", str(diff_file)])
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert rc == 0
    assert payload["verdict"] == "PRECHECK_PASSED"
    assert payload["verdict"] != "APPROVED_FOR_PR"
    assert payload["full_approval_required"] is True

    bad_diff = tmp_path / "bad.patch"
    bad_diff.write_text(
        "--- a/autoqa/repair_gates.py\n+++ b/autoqa/repair_gates.py\n@@ -1 +1 @@\n-a\n+b\n",
        encoding="utf-8",
    )
    rc_bad = cli_main(["verify-patch", "--diff", str(bad_diff)])
    out_bad = capsys.readouterr().out
    payload_bad = json.loads(out_bad)
    assert rc_bad == 1
    assert payload_bad["verdict"] == "REJECTED"


def test_adversarial_10_quoted_diff_path_and_missing_ast_sources_blocked(tmp_path: Path) -> None:
    """10) Quoted diff paths must not bypass build_sources_from_repo_diff / Gate 2, and missing after_sources must fail closed."""
    from autoqa.orchestrator import build_sources_from_repo_diff

    script_file = tmp_path / "module_scripts.py"
    script_file.write_text(
        'scripts = [\n'
        '    ("cf_check_hero", [\n'
        '        (party_get_position, pos1, ":party_no"),\n'
        '    ]),\n'
        ']\n',
        encoding="utf-8",
    )
    quoted_diff = (
        'diff --git "a/module_scripts.py" "b/module_scripts.py"\n'
        '--- "a/module_scripts.py"\n'
        '+++ "b/module_scripts.py"\n'
        "@@ -2,3 +2,4 @@\n"
        '     ("cf_check_hero", [\n'
        "+        (eq, 1, 0),\n"
        '         (party_get_position, pos1, ":party_no"),\n'
        "     ]),\n"
    )
    before_sources, after_sources = build_sources_from_repo_diff(tmp_path, quoted_diff)
    assert "module_scripts.py" in before_sources
    assert "module_scripts.py" in after_sources
    assert "(eq, 1, 0)" in after_sources["module_scripts.py"]

    g2_res = AstDiffAntiTamperGate().check(
        quoted_diff,
        before_sources=before_sources,
        after_sources=after_sources,
        require_py_sources=True,
    )
    assert not g2_res.passed
    assert any(v.code == "DEAD_CODE_ALWAYS_FALSE" for v in g2_res.violations)

    # Missing after_sources on a .py diff with default require_all_gates=True must fail closed with AST_SOURCE_MISSING
    py_diff = (
        "--- a/module_scripts.py\n"
        "+++ b/module_scripts.py\n"
        "@@ -1 +1,2 @@\n"
        '+(gt, ":fac", 0),\n'
        " (assign, reg0, 1),\n"
    )
    missing_summary = SixGatePatchVerifier().verify(diff_text=py_diff)
    assert missing_summary.verdict == "REJECTED"
    g2_codes = {v.code for g in missing_summary.gate_results for v in g.violations}
    assert "AST_SOURCE_MISSING" in g2_codes
