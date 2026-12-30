"""Offline unit tests for Stage 1 Pure Native Linux Warband AutoQA gates."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from autoqa.cli import main as cli_main
from autoqa.config_gen import SilentLaunchConfig, write_silent_launch_files
from autoqa.sourcemap import build_sourcemap, resolve_rgl_log
from autoqa.static_audit import parse_dds_header, parse_openbrf_dump, run_static_audit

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
    assert "exec ./mb_warband_linux" in entrypoint
    assert "type null" in asound
