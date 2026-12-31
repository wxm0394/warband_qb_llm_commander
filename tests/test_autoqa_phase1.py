"""Offline unit tests for Stage 1 Pure Native Linux Warband AutoQA gates."""

from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path

import pytest

from autoqa.cli import main as cli_main
from autoqa.config_gen import SilentLaunchConfig, write_silent_launch_files
from autoqa.sourcemap import build_sourcemap, resolve_rgl_log
from autoqa.static_audit import (
    BrfInventory,
    parse_dds_header,
    parse_openbrf_dump,
    run_openbrf_dump,
    run_static_audit,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_dds_bytes(width: int = 256, height: int = 256, fourcc: bytes = b"DXT5", mips: int = 5) -> bytes:
    header = bytearray(128)
    header[0:4] = b"DDS "
    struct.pack_into("<7I", header, 4, 124, 0x1007, height, width, 0, 0, mips)
    struct.pack_into("<I4s", header, 80, 0x4, fourcc)
    return bytes(header) + b"\x00" * 16


# ---------------------------------------------------------------------------
# 1. Silent launcher-free config generator
# ---------------------------------------------------------------------------
def test_silent_config_logic_stress_and_studio_visual(tmp_path: Path) -> None:
    cfg_stress = SilentLaunchConfig(module_name="MyTotalConversionMod", language="en", profile="logic_stress")
    written = write_silent_launch_files(tmp_path, cfg_stress)

    assert written["last_module_warband"].read_text(encoding="ascii") == "MyTotalConversionMod\n"
    assert written["language.txt"].read_text(encoding="ascii") == "en\n"
    rgl_stress = written["rgl_config.txt"].read_text(encoding="ascii")
    assert "texture_detail = 70" in rgl_stress
    assert "render_buffer_size = 15" in rgl_stress
    assert "max_framerate = 60" in rgl_stress
    assert "start_windowed = 1" in rgl_stress
    assert "force_single_threading = 1" in rgl_stress

    cfg_studio = SilentLaunchConfig(module_name="MyTotalConversionMod", language="cns", profile="studio_visual")
    written_studio = write_silent_launch_files(tmp_path, cfg_studio)
    rgl_studio = written_studio["rgl_config.txt"].read_text(encoding="ascii")
    assert "texture_detail = 100" in rgl_studio
    assert "use_environment_shadows = 1" in rgl_studio


def test_silent_config_rejects_unsafe_resolution_or_fps() -> None:
    with pytest.raises(ValueError, match="minimum 640x480"):
        SilentLaunchConfig(module_name="Native", display_width=320, display_height=240).validate()
    with pytest.raises(ValueError, match="max_framerate"):
        SilentLaunchConfig(module_name="Native", max_framerate=240).validate()
    with pytest.raises(ValueError, match="Invalid module_name"):
        SilentLaunchConfig(module_name='"Native"').validate()


# ---------------------------------------------------------------------------
# 2. AST Sourcemap & rgl_log.txt reverse lookup
# ---------------------------------------------------------------------------
def test_build_sourcemap_and_resolve_rgl_log(tmp_path: Path) -> None:
    ms_dir = tmp_path / "ms"
    ms_dir.mkdir()
    (ms_dir / "module_scripts.py").write_text(
        """scripts = [
    ("shield_item_set_banner", [
        (assign, ":fac", 1),
        (faction_get_slot, ":banner", ":fac", 10),
    ]),
]
""",
        encoding="utf-8",
    )
    (ms_dir / "module_simple_triggers.py").write_text(
        """simple_triggers = [
    (24.0, [
        (party_set_icon, "p_main_party", 864),
    ]),
]
""",
        encoding="utf-8",
    )
    (ms_dir / "module_game_menus.py").write_text(
        """game_menus = [
    ("start_game_3", 0, "desc", "none", [], [
        ("custom_battle_scenario_1", [], "Start", [
            (assign, 0, 1),
        ]),
    ]),
]
""",
        encoding="utf-8",
    )

    out_json = tmp_path / "build_sourcemap.json"
    smap = build_sourcemap(ms_dir, out_path=out_json)
    assert out_json.is_file()
    assert len(smap["blocks"]["script"]["shield_item_set_banner"]) == 2

    log_text = """
WARNING: UNABLE TO MAP GAME SCRIPT CODE: game_missile_launch
SCRIPT ERROR ON OPCODE 522: Invalid Faction ID: 536870912; LINE NO: 1:
At script: shield_item_set_banner.
SCRIPT ERROR ON OPCODE 1677: Invalid Map Icon ID: 864; LINE NO: 0:
At Simple trigger no: 0.
Illegal lvalue in statement; Opcode = 2133; LINE NO: 0:
At menu_start_game_3 Item mno_custom_battle_scenario_1_consequence.
RGL ERROR: get_object failed for mesh: broken_helmet
"""
    resolved = resolve_rgl_log(log_text, sourcemap=smap)
    # Benign game_missile_launch warning must be filtered out
    assert len(resolved) == 4

    e0 = resolved[0]
    assert e0.opcode_id == 522
    assert e0.opcode_name == "faction_get_slot"
    assert e0.file_path == "module_scripts.py"
    assert e0.start_line == 4

    e1 = resolved[1]
    assert e1.opcode_id == 1677
    assert e1.opcode_name == "party_set_icon"
    assert e1.file_path == "module_simple_triggers.py"
    assert e1.start_line == 3

    e2 = resolved[2]
    assert e2.opcode_id == 2133
    assert e2.opcode_name == "assign"
    assert e2.file_path == "module_game_menus.py"
    assert e2.start_line == 4

    e3 = resolved[3]
    assert e3.kind == "rgl_error"
    assert "broken_helmet" in e3.message


# ---------------------------------------------------------------------------
# 3. Static Asset Audit (BRF/DDS/Case/Font/GLShaders/Skinning)
# ---------------------------------------------------------------------------
def test_static_audit_catches_all_six_defect_classes(tmp_path: Path) -> None:
    mod = tmp_path / "BrokenMod"
    (mod / "Textures").mkdir(parents=True)
    (mod / "Data").mkdir(parents=True)
    (mod / "GLShaders").mkdir(parents=True)
    (mod / "GLShadersOptimized").mkdir(parents=True)

    # module.ini missing scan_module_textures = 1 and out-of-order load_mod_resource
    (mod / "module.ini").write_text(
        "load_mod_resource = my_mod_pack\nload_resource = textures\n",
        encoding="utf-8",
    )
    # Compiled txt referencing a missing mesh
    (mod / "meshes.txt").write_text("mesh_broken 0 missing_mesh_01 0 0 0 0 0 0 0 0 0\n", encoding="utf-8")

    # Case mismatch on FONT.DDS (plus wrong DXT1 FourCC), Data/FONT_DATA.XML, and Tunic1.dds
    (mod / "Textures" / "FONT.DDS").write_bytes(_make_dds_bytes(fourcc=b"DXT1"))
    (mod / "Data" / "FONT_DATA.XML").write_text("<FontData/>", encoding="utf-8")
    (mod / "Textures" / "Tunic1.dds").write_bytes(_make_dds_bytes(fourcc=b"DXT5"))
    (mod / "Textures" / "orphan_unused.dds").write_bytes(_make_dds_bytes(width=300, height=300, fourcc=b"DXT1"))

    # GLShaders/techniques.xml declaring a shader absent from GLShadersOptimized/
    (mod / "GLShaders" / "techniques.xml").write_text(
        '<techniques><technique name="t1" vs="vs_missing" fs="fs_ok"/></techniques>',
        encoding="utf-8",
    )
    (mod / "GLShadersOptimized" / "fs_ok.glsl").write_text("// ok\n", encoding="utf-8")

    dump = """
Mesh: armor_rigged rigged mat=mat_armor
Material: mat_armor diffuse=tunic1 shader=standart_nospec
Material: mat_ghost diffuse=none shader=standart_nospec
Texture: tunic1
"""
    inv = parse_openbrf_dump(dump)
    report = run_static_audit(mod, brf_inventory=inv)
    codes = {f.code for f in report.findings}

    assert not report.passed
    assert "MODULE_INI_SCAN_TEXTURES_OFF" in codes
    assert "MODULE_INI_LOAD_ORDER" in codes
    assert "FONT_CASE_MISMATCH" in codes
    assert "FONT_DDS_NOT_DXT5" in codes
    assert "FONT_XML_CASE_MISMATCH" in codes
    assert "TEXTURE_CASE_MISMATCH" in codes
    assert "DDS_NON_POT_DIMENSION" in codes
    assert "DDS_ORPHAN_TEXTURE" in codes
    assert "GLSHADER_FILE_MISSING" in codes
    assert "BROKEN_MESH_REF" in codes
    assert "GHOST_MATERIAL" in codes
    assert "SKINNING_SHADER_MISMATCH" in codes


def test_static_audit_clean_mod_and_hlsl_boundary_warning(tmp_path: Path) -> None:
    mod = tmp_path / "CleanMod"
    (mod / "Textures").mkdir(parents=True)
    (mod / "Data").mkdir(parents=True)

    (mod / "module.ini").write_text(
        "scan_module_textures = 1\nload_resource = textures\nload_mod_resource = my_pack\n",
        encoding="utf-8",
    )
    (mod / "mb.fx").write_text("// DX9 HLSL shader\n", encoding="utf-8")
    (mod / "Textures" / "font.dds").write_bytes(_make_dds_bytes(fourcc=b"DXT5"))
    (mod / "Data" / "font_data.xml").write_text("<FontData/>", encoding="utf-8")
    (mod / "Textures" / "tunic1.dds").write_bytes(_make_dds_bytes(fourcc=b"DXT5"))

    hdr = parse_dds_header(mod / "Textures" / "font.dds")
    assert hdr["valid"] is True and hdr["fourcc"] == "DXT5"

    dump_file = tmp_path / "openbrf_dump.json"
    dump_file.write_text(
        json.dumps(
            {
                "meshes": ["tunic_mesh"],
                "rigged_meshes": {"tunic_mesh": "mat_tunic"},
                "materials": {"mat_tunic": {"diffuse": "tunic1", "bump": "", "shader": "iron_shader_skin"}},
                "textures": ["tunic1"],
                "shaders": ["iron_shader_skin"],
            }
        ),
        encoding="utf-8",
    )

    out_report = tmp_path / "audit.json"
    rc = cli_main(["static-audit", "--mod-dir", str(mod), "--openbrf-dump", str(dump_file), "--out", str(out_report)])
    assert rc == 0
    saved = json.loads(out_report.read_text(encoding="utf-8"))
    assert saved["passed"] is True
    assert [f["code"] for f in saved["findings"]] == ["SHADER_PORT_MISSING"]


# ---------------------------------------------------------------------------
# 4. Docker 32-bit baseline & entrypoint invariants
# ---------------------------------------------------------------------------
def test_stage1_docker_baseline_invariants() -> None:
    dockerfile = (REPO_ROOT / "docker" / "warband-32bit" / "Dockerfile").read_text(encoding="utf-8")
    entrypoint = (REPO_ROOT / "docker" / "warband-32bit" / "entrypoint.sh").read_text(encoding="utf-8")
    asound = (REPO_ROOT / "docker" / "warband-32bit" / "asound.conf").read_text(encoding="utf-8")

    assert "dpkg --add-architecture i386" in dockerfile
    assert "libcurl3-gnutls:i386" in dockerfile
    assert "libsdl2-2.0-0:i386" in dockerfile
    assert "libasound2:i386" in dockerfile
    assert "SDL_AUDIODRIVER=dummy" in dockerfile
    assert "SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS=0" in dockerfile
    assert "libQt5Widgets" not in dockerfile and "libqtgui4" not in dockerfile

    assert "libSDL2-2.0.so.0" in entrypoint
    assert "ldd" in entrypoint and "ELFCLASS64" in entrypoint
    assert "autoqa.config_gen" in entrypoint
    assert "exec ./mb_warband_linux" not in entrypoint
    assert "./mb_warband_linux &" in entrypoint
    assert "APP_PID=$!" in entrypoint
    assert "trap forward_sig INT TERM" in entrypoint
    assert "trap cleanup EXIT" in entrypoint
    assert 'wait "${XVFB_PID}"' in entrypoint
    assert 'wait "${APP_PID}"' in entrypoint
    assert 'exit "${RC}"' in entrypoint
    assert "type null" in asound


# ---------------------------------------------------------------------------
# 5. P1 Regression Tests (sourcemap / static_audit / setup_casefold_storage / config_gen)
# ---------------------------------------------------------------------------
def test_config_gen_rejects_dot_module_and_newline_language() -> None:
    with pytest.raises(ValueError, match="Invalid module_name"):
        SilentLaunchConfig(module_name="..").validate()
    with pytest.raises(ValueError, match="Invalid module_name"):
        SilentLaunchConfig(module_name=".").validate()
    with pytest.raises(ValueError, match="Invalid language code"):
        SilentLaunchConfig(module_name="Native", language="en\nbad").validate()
    with pytest.raises(ValueError, match="Invalid language code"):
        SilentLaunchConfig(module_name="Native", language="en\n").validate()


def test_sourcemap_mission_template_dialog_trigger_opflags_and_wreck_concat(tmp_path: Path) -> None:
    ms_dir = tmp_path / "ms_p1"
    ms_dir.mkdir()
    (ms_dir / "module_scripts.py").write_text(
        """extra_scripts = []
scripts = [
    ("first_script", [
        (assign, ":x", 1),
    ]),
] + [
    ("concat_script", [
        (neg|eq, ":x", 0),
    ]),
]
scripts += [
    ("aug_script", [
        (this_or_next|ge, ":x", 2),
    ]),
]
""",
        encoding="utf-8",
    )
    (ms_dir / "module_mission_templates.py").write_text(
        """mission_templates = [
    ("lead_charge", 0, 0, "desc", [], [
        (1.0, 0.0, 0.0, [
            (eq, ":cond_var", 1),
        ], [
            (finish_mission, 0),
        ]),
    ]),
]
""",
        encoding="utf-8",
    )
    (ms_dir / "module_triggers.py").write_text(
        """triggers = [
    (24.0, 0.0, 0.0, [
        (gt, ":gold", 0),
    ], [
        (assign, ":gold", 10),
    ]),
]
""",
        encoding="utf-8",
    )
    (ms_dir / "module_dialogs.py").write_text(
        """dialogs = [
    [0, "start", [
        (eq, ":talked", 0),
    ], "Hello", "close_window", [
        (assign, ":talked", 1),
    ]],
]
""",
        encoding="utf-8",
    )

    smap = build_sourcemap(ms_dir)
    assert "first_script" in smap["blocks"]["script"]
    assert "concat_script" in smap["blocks"]["script"]
    assert "aug_script" in smap["blocks"]["script"]

    neg_eq_signed = (0x80000000 | 31) - (1 << 32)  # -2147483617
    neg_eq_unsigned = 0x80000000 | 31
    this_or_next_ge = 0x40000000 | 30

    log_text = f"""
SCRIPT ERROR ON OPCODE {neg_eq_signed}: Bad compare; LINE NO: 0:
At script: concat_script.
SCRIPT ERROR ON OPCODE {this_or_next_ge}: Bad ge; LINE NO: 0:
At script: aug_script.
SCRIPT ERROR ON OPCODE {neg_eq_unsigned}: Bad mt cond; LINE NO: 0:
At Mission Template lead_charge trigger no: 0 (conditions).
SCRIPT ERROR ON OPCODE 1907: Bad mt conseq; LINE NO: 0:
At Mission Template lead_charge trigger no: 0 consequences.
SCRIPT ERROR ON OPCODE 32: Bad trig cond; LINE NO: 0:
At Trigger no: 0 conditions.
SCRIPT ERROR ON OPCODE 2133: Bad dlg conseq; LINE NO: 0:
At Dialog: 0.
SCRIPT ERROR ON OPCODE 31: Bad dlg cond; LINE NO: 0:
At Dialog: 0 (conditions).
"""
    resolved = resolve_rgl_log(log_text, sourcemap=smap)
    assert len(resolved) == 7

    assert resolved[0].opcode_name == "neg|eq"
    assert resolved[0].file_path == "module_scripts.py"
    assert resolved[1].opcode_name == "this_or_next|ge"
    assert resolved[1].file_path == "module_scripts.py"
    assert resolved[2].block_type == "mission_template"
    assert resolved[2].block_key == "lead_charge:0:cond"
    assert resolved[2].opcode_name == "neg|eq"
    assert resolved[2].file_path == "module_mission_templates.py"
    assert resolved[3].block_type == "mission_template"
    assert resolved[3].block_key == "lead_charge:0:conseq"
    assert resolved[3].opcode_name == "finish_mission"
    assert resolved[3].file_path == "module_mission_templates.py"
    assert resolved[4].block_type == "trigger"
    assert resolved[4].block_key == "0:cond"
    assert resolved[4].file_path == "module_triggers.py"
    assert resolved[5].block_type == "dialog"
    assert resolved[5].block_key == "0:conseq"
    assert resolved[5].file_path == "module_dialogs.py"
    assert resolved[6].block_type == "dialog"
    assert resolved[6].block_key == "0:cond"
    assert resolved[6].file_path == "module_dialogs.py"


def test_static_audit_base_whitelist_dds_header_multi_mesh_and_map_icons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_dir = tmp_path / "BaseGame"
    (base_dir / "Textures").mkdir(parents=True)
    (base_dir / "CommonRes").mkdir(parents=True)
    (base_dir / "Textures" / "native_tex.dds").write_bytes(_make_dds_bytes(fourcc=b"DXT5"))
    (base_dir / "CommonRes" / "native_weapons.brf").write_bytes(b"\x00native_sword_mesh\x00")

    mod = tmp_path / "WhitelistMod"
    (mod / "Textures").mkdir(parents=True)
    (mod / "module.ini").write_text("scan_module_textures = 1\n", encoding="utf-8")

    # Uncompressed DDS (pf_flags=0x40 DDPF_RGB, no DDPF_FOURCC)
    uncomp_header = bytearray(128)
    uncomp_header[0:4] = b"DDS "
    struct.pack_into("<7I", uncomp_header, 4, 124, 0x1007, 128, 128, 0, 0, 1)
    struct.pack_into("<I4s", uncomp_header, 80, 0x40, b"\x00\x00\x00\x00")
    uncomp_dds = mod / "Textures" / "ui_uncompressed.dds"
    uncomp_dds.write_bytes(bytes(uncomp_header) + b"\x00" * 64)

    hdr_uncomp = parse_dds_header(uncomp_dds)
    assert hdr_uncomp["valid"] is True
    assert hdr_uncomp["fourcc"] == "UNCOMPRESSED"

    # Verify parse_dds_header reads only 128 bytes even on a large file
    large_dds = mod / "Textures" / "large_tex.dds"
    large_dds.write_bytes(_make_dds_bytes(fourcc=b"DXT1") + b"\x00" * 4096)
    read_sizes: list[int] = []
    orig_open = Path.open

    class _SpyReader:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

        def read(self, size: int = -1):
            read_sizes.append(size)
            return self._inner.read(size)

    def _spy_open(self: Path, *args, **kwargs):
        fh = orig_open(self, *args, **kwargs)
        if self == large_dds:
            return _SpyReader(fh)
        return fh

    monkeypatch.setattr(Path, "open", _spy_open)
    hdr_large = parse_dds_header(large_dds)
    assert hdr_large["valid"] is True
    assert read_sizes == [128]
    monkeypatch.undo()

    # item_kinds1.txt with mesh_count=2 (1st in base_game_dir, 2nd missing) + map_icons.txt missing mesh
    (mod / "item_kinds1.txt").write_text(
        "itm_dual Dual_Blade Dual_Blades 2 native_sword_mesh 0 missing_scabbard_mesh 3458764513820540928 0\n",
        encoding="utf-8",
    )
    (mod / "map_icons.txt").write_text(
        "map_icons_file version 1\n1\ncamp_icon 0 missing_map_icon_mesh 0.200000 0 0 0 0\n",
        encoding="utf-8",
    )

    inv = BrfInventory(
        meshes={"mod_only_mesh"},
        textures={"native_tex", "ui_uncompressed", "large_tex"},
    )
    report = run_static_audit(mod, brf_inventory=inv, base_game_dir=base_dir)
    codes_and_msgs = [(f.code, f.message) for f in report.findings]

    # Native texture & Native mesh must NOT be flagged
    assert not any(c == "TEXTURE_MISSING" for c, _ in codes_and_msgs)
    assert not any(c == "DDS_INVALID_HEADER" for c, _ in codes_and_msgs)
    assert not any("native_sword_mesh" in m for _, m in codes_and_msgs)
    # Second item mesh & map_icons mesh MUST be flagged
    assert any(c == "BROKEN_MESH_REF" and "missing_scabbard_mesh" in m for c, m in codes_and_msgs)
    assert any(c == "BROKEN_MESH_REF" and "missing_map_icon_mesh" in m for c, m in codes_and_msgs)

    # Verify run_openbrf_dump passes timeout, QT_QPA_PLATFORM=offscreen, and supports file or stdout
    captured_calls: list[dict[str, object]] = []

    def _fake_run(cmd, **kwargs):
        captured_calls.append({"cmd": cmd, "kwargs": kwargs})
        Path(cmd[3]).write_text("Mesh: dumped_from_file\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    dumped_inv = run_openbrf_dump(Path("/usr/bin/openbrf"), mod)
    assert "dumped_from_file" in dumped_inv.meshes
    assert captured_calls[0]["kwargs"]["timeout"] == 120
    assert captured_calls[0]["kwargs"]["env"]["QT_QPA_PLATFORM"] == "offscreen"


def test_setup_casefold_storage_security_guards() -> None:
    script = REPO_ROOT / "scripts" / "setup_casefold_storage.sh"
    text = script.read_text(encoding="utf-8")
    assert "realpath -m" in text
    assert "mountpoint -q" in text
    assert "zfs get -H -o value mountpoint" in text
    assert "^[A-Za-z0-9._-]+$" in text

    # Traversal into /var/lib/docker must be rejected (exit 3)
    res_docker = subprocess.run(
        [
            "bash",
            str(script),
            "--mode",
            "ext4-loopback",
            "--image",
            "/var/lib/docker/../docker/x.img",
            "--mount-dir",
            "/tmp/warband_casefold_test",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
    )
    assert res_docker.returncode == 3

    # Path traversal in --mod-name must be rejected (exit 2)
    res_mod = subprocess.run(
        [
            "bash",
            str(script),
            "--mode",
            "ext4-loopback",
            "--image",
            "/tmp/warband_test.img",
            "--mount-dir",
            "/tmp/warband_casefold_test",
            "--mod-name",
            "../../evil",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
    )
    assert res_mod.returncode == 2

    # Missing argument value must not crash with unbound variable
    res_missing = subprocess.run(
        ["bash", str(script), "--mode"],
        capture_output=True,
        text=True,
    )
    assert res_missing.returncode == 2
    assert "unbound variable" not in res_missing.stderr.lower()
