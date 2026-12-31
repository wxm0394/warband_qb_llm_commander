"""Stage 1 Static Asset, Case-Sensitivity, DDS, Font, and GLShader Pre-Flight Audit.

Implements the six deterministic pre-launch gates from the Native Linux Warband AutoQA blueprint:
1. Broken BRF/TXT references & ghost materials (empty diffuse slot).
2. `module.ini` resource load order (`load_mod_resource`, `load_resource = textures`, `scan_module_textures = 1`).
3. Strict Linux case-sensitivity audit for BRF textures and `font.dds` / `font_data.xml`.
4. Binary DDS header verification (magic, FourCC DXT1/DXT3/DXT5, `font.dds` DXT5 rule, mipmaps, orphan DDS).
5. OpenGL `GLShaders/techniques.xml` vs `GLShadersOptimized/*.glsl` crash redline + `.fx` `SHADER_PORT_MISSING`.
6. Rigged (skinned) mesh vs skinning shader mismatch warning.
"""

from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DDS_MAGIC = b"DDS "
DDS_HEADER_SIZE = 128
DDPF_FOURCC = 0x4
_VALID_COMPRESSED_FOURCCS = ("DXT1", "DXT3", "DXT5", "DX10")

_SKINNING_SHADER_HINTS = ("skin", "iron_shader_skin", "agent_shader", "bump_skin", "standart_nospec_skin")


@dataclass(frozen=True)
class AuditFinding:
    code: str
    severity: str  # "ERROR" | "WARNING"
    path: str
    message: str


@dataclass
class BrfInventory:
    meshes: set[str] = field(default_factory=set)
    rigged_meshes: dict[str, str] = field(default_factory=dict)  # mesh_name -> material_name
    materials: dict[str, dict[str, Any]] = field(default_factory=dict)  # mat -> {diffuse, bump, shader}
    textures: set[str] = field(default_factory=set)
    shaders: set[str] = field(default_factory=set)


@dataclass
class StaticAuditReport:
    mod_dir: str
    findings: list[AuditFinding] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "ERROR")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == "WARNING")

    @property
    def passed(self) -> bool:
        return self.error_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "mod_dir": self.mod_dir,
            "passed": self.passed,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "findings": [asdict(f) for f in self.findings],
        }


def parse_dds_header(dds_path: Path) -> dict[str, Any]:
    """Parse standard 128-byte binary DDS header (magic, dimensions, mipmaps, FourCC)."""
    with dds_path.open("rb") as f:
        raw = f.read(DDS_HEADER_SIZE)
    if len(raw) < DDS_HEADER_SIZE or raw[:4] != DDS_MAGIC:
        return {"valid": False, "error": "Invalid DDS magic or truncated header (<128 bytes)"}

    # DDS_HEADER layout starting at offset 4:
    # dwSize(4), dwFlags(4), dwHeight(4), dwWidth(4), dwPitchOrLinearSize(4),
    # dwDepth(4), dwMipMapCount(4), dwReserved1[11](44), ddspf(32 bytes starting at offset 76)
    dw_size, _flags, height, width, _pitch, _depth, mip_count = struct.unpack_from("<7I", raw, 4)
    pf_flags, fourcc_bytes = struct.unpack_from("<I4s", raw, 80)
    has_fourcc = bool(pf_flags & DDPF_FOURCC)
    if has_fourcc:
        fourcc = fourcc_bytes.decode("ascii", errors="replace").rstrip("\x00")
    else:
        fourcc = "UNCOMPRESSED"

    valid = dw_size == 124 and width > 0 and height > 0
    if valid and has_fourcc and fourcc not in _VALID_COMPRESSED_FOURCCS:
        return {
            "valid": False,
            "error": f"Unsupported DDS FourCC {fourcc!r}",
            "width": width,
            "height": height,
            "mip_count": mip_count,
            "pf_flags": pf_flags,
            "fourcc": fourcc,
        }
    return {
        "valid": valid,
        "width": width,
        "height": height,
        "mip_count": mip_count,
        "pf_flags": pf_flags,
        "fourcc": fourcc,
    }


def _is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def parse_openbrf_dump(dump_text: str) -> BrfInventory:
    """Parse OpenBRF Redux `--dump` text or structured JSON dump into BrfInventory."""
    stripped = dump_text.strip()
    inv = BrfInventory()
    if not stripped:
        return inv

    # Support JSON manifest format produced by OpenBRF wrapper scripts
    if stripped.startswith("{"):
        data = json.loads(stripped)
        inv.meshes.update(data.get("meshes", []))
        inv.rigged_meshes.update(data.get("rigged_meshes", {}))
        inv.materials.update(data.get("materials", {}))
        inv.textures.update(data.get("textures", []))
        inv.shaders.update(data.get("shaders", []))
        return inv

    # Parse plain-text OpenBRF --dump lines:
    #   Mesh: <name> [rigged] [mat=<mat>]
    #   Material: <name> diffuse=<tex> bump=<tex> shader=<shader>
    #   Texture: <name>
    #   Shader: <name>
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("Mesh:"):
            parts = line[5:].strip().split()
            if parts:
                mesh_name = parts[0]
                inv.meshes.add(mesh_name)
                is_rigged = "rigged" in parts[1:]
                mat_name = ""
                for tok in parts[1:]:
                    if tok.startswith("mat="):
                        mat_name = tok.split("=", 1)[1]
                if is_rigged:
                    inv.rigged_meshes[mesh_name] = mat_name
        elif line.startswith("Material:"):
            parts = line[9:].strip().split()
            if parts:
                mat_name = parts[0]
                meta: dict[str, Any] = {"diffuse": "", "bump": "", "shader": ""}
                for tok in parts[1:]:
                    if "=" in tok:
                        k, v = tok.split("=", 1)
                        if k in meta:
                            meta[k] = "" if v in ("none", "NULL", "-") else v
                inv.materials[mat_name] = meta
        elif line.startswith("Texture:"):
            tex = line[8:].strip().split()[0]
            if tex:
                inv.textures.add(tex)
        elif line.startswith("Shader:"):
            sh = line[7:].strip().split()[0]
            if sh:
                inv.shaders.add(sh)
    return inv


def run_openbrf_dump(openbrf_bin: Path, mod_dir: Path, timeout: int = 120) -> BrfInventory:
    """Invoke native Linux OpenBRF Redux headless `--dump` across module BRF resources."""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    with tempfile.TemporaryDirectory(prefix="openbrf_dump_") as tmp_dir:
        out_txt = Path(tmp_dir) / "dump.txt"
        proc = subprocess.run(
            [str(openbrf_bin), "--dump", str(mod_dir), str(out_txt)],
            capture_output=True,
            text=True,
            check=True,
            timeout=timeout,
            env=env,
        )
        if out_txt.is_file():
            file_text = out_txt.read_text(encoding="utf-8", errors="replace")
            if file_text.strip():
                return parse_openbrf_dump(file_text)
        return parse_openbrf_dump(proc.stdout)


def _load_base_game_meshes(base_game_dir: Path) -> set[str]:
    """Collect mesh identifiers from Native `CommonRes/` BRF packs for whitelist matching."""
    meshes: set[str] = set()
    common_res = base_game_dir / "CommonRes"
    if not common_res.is_dir():
        return meshes
    for brf_path in common_res.iterdir():
        if not brf_path.is_file():
            continue
        if brf_path.suffix.lower() == ".brf":
            meshes.add(brf_path.stem)
            raw = brf_path.read_bytes()
            for tok in re.findall(rb"[A-Za-z0-9_.-]{2,64}", raw):
                meshes.add(tok.decode("ascii", errors="ignore"))
    return meshes


def parse_map_icons_mesh_refs(map_icons_txt: Path) -> list[tuple[str, str]]:
    """Extract mesh names referenced by compiled Warband `map_icons.txt`."""
    refs: list[tuple[str, str]] = []
    if not map_icons_txt.is_file():
        return refs
    for raw_line in map_icons_txt.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw_line.strip().split()
        if len(parts) < 4 or parts[0] == "map_icons_file":
            continue
        if not (parts[0][0].isalpha() or parts[0][0] == "_"):
            continue
        if not re.fullmatch(r"-?\d+", parts[1]):
            continue
        refs.append(("map_icons.txt", parts[2]))
    return refs


def _extract_txt_mesh_refs(mod_dir: Path) -> list[tuple[str, str]]:
    """Extract mesh names referenced by compiled Warband `.txt` tables (meshes.txt / map_icons.txt / scene_props.txt / item_kinds1.txt)."""
    refs: list[tuple[str, str]] = []
    # meshes.txt: "mesh_<id> <flags> <resource_name> ..."
    meshes_txt = mod_dir / "meshes.txt"
    if meshes_txt.is_file():
        for line in meshes_txt.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.strip().split()
            if len(parts) >= 3 and parts[0].startswith("mesh_"):
                refs.append(("meshes.txt", parts[2]))

    # map_icons.txt: "<icon_id> <flags> <mesh_name> <scale> ..."
    refs.extend(parse_map_icons_mesh_refs(mod_dir / "map_icons.txt"))

    # scene_props.txt: "spr_<id> <flags> <hit_points> <mesh_name> <collision_mesh>"
    spr_txt = mod_dir / "scene_props.txt"
    if spr_txt.is_file():
        for line in spr_txt.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.strip().split()
            if len(parts) >= 4 and parts[0].startswith("spr_"):
                refs.append(("scene_props.txt", parts[3]))

    # item_kinds1.txt: "itm_<id> <name> <plural_name> <mesh_count> <mesh_0> <mod_bits_0> <mesh_1> <mod_bits_1> ..."
    items_txt = mod_dir / "item_kinds1.txt"
    if items_txt.is_file():
        for line in items_txt.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.strip().split()
            if len(parts) >= 5 and parts[0].startswith("itm_"):
                if parts[3].isdigit():
                    mesh_count = int(parts[3])
                    for k in range(mesh_count):
                        idx = 4 + 2 * k
                        if idx < len(parts):
                            refs.append(("item_kinds1.txt", parts[idx]))
    return refs


def audit_module_ini(mod_dir: Path) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    ini_path = mod_dir / "module.ini"
    if not ini_path.is_file():
        return findings

    scan_mod_tex = False
    seen_textures_base = False
    load_mod_before_textures = False

    for raw_line in ini_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if re.match(r"^scan_module_textures\s*=\s*1$", line):
            scan_mod_tex = True
        elif re.match(r"^load_resource\s*=\s*textures\b", line):
            seen_textures_base = True
        elif re.match(r"^load_mod_resource\s*=", line):
            if not seen_textures_base:
                load_mod_before_textures = True

    if not scan_mod_tex:
        findings.append(
            AuditFinding(
                code="MODULE_INI_SCAN_TEXTURES_OFF",
                severity="ERROR",
                path="module.ini",
                message="scan_module_textures = 1 is missing or disabled; mod Textures/ will not be loaded.",
            )
        )
    if seen_textures_base and load_mod_before_textures:
        findings.append(
            AuditFinding(
                code="MODULE_INI_LOAD_ORDER",
                severity="WARNING",
                path="module.ini",
                message="load_mod_resource appears before `load_resource = textures`; verify texture/material dependency ordering.",
            )
        )
    return findings


def audit_fonts_and_case(
    mod_dir: Path,
    inv: BrfInventory | None,
    base_game_dir: Path | None = None,
    base_brf_inventory: BrfInventory | None = None,
) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    textures_dir = mod_dir / "Textures"
    data_dir = mod_dir / "Data"

    base_tex_files: set[str] = set()
    if base_game_dir is not None:
        base_tex_dir = Path(base_game_dir) / "Textures"
        if base_tex_dir.is_dir():
            base_tex_files.update(p.name for p in base_tex_dir.iterdir() if p.is_file())
    if base_brf_inventory is not None:
        for tex in base_brf_inventory.textures:
            base_tex_files.add(tex if tex.lower().endswith(".dds") else f"{tex}.dds")

    # 1. Native Linux font case-sensitivity & DXT5 check (Section 2.2)
    if textures_dir.is_dir():
        actual_tex_files = {p.name for p in textures_dir.iterdir() if p.is_file()}
        lower_tex_map = {name.lower(): name for name in actual_tex_files}

        if "font.dds" in lower_tex_map:
            actual_font = lower_tex_map["font.dds"]
            if actual_font != "font.dds":
                findings.append(
                    AuditFinding(
                        code="FONT_CASE_MISMATCH",
                        severity="ERROR",
                        path=f"Textures/{actual_font}",
                        message=f"Found Textures/{actual_font} instead of lowercase Textures/font.dds (causes blank/yellow-block menus on Linux).",
                    )
                )
            hdr = parse_dds_header(textures_dir / actual_font)
            if not hdr.get("valid") or hdr.get("fourcc") != "DXT5":
                findings.append(
                    AuditFinding(
                        code="FONT_DDS_NOT_DXT5",
                        severity="ERROR",
                        path=f"Textures/{actual_font}",
                        message=f"Custom font.dds must be valid DXT5 for OpenGL SOIL loader (got fourcc={hdr.get('fourcc')!r}, valid={hdr.get('valid')}).",
                    )
                )

        # 2. Strict case-sensitive BRF texture audit + DDS header & orphan checks
        referenced_dds_lower: set[str] = {"font.dds"}
        if inv is not None:
            for tex_ref in sorted(inv.textures):
                expected = tex_ref if tex_ref.lower().endswith(".dds") else f"{tex_ref}.dds"
                referenced_dds_lower.add(expected.lower())
                if expected not in actual_tex_files and expected not in base_tex_files:
                    if expected.lower() in lower_tex_map:
                        findings.append(
                            AuditFinding(
                                code="TEXTURE_CASE_MISMATCH",
                                severity="ERROR",
                                path=f"Textures/{lower_tex_map[expected.lower()]}",
                                message=f"BRF references {expected!r} but disk has {lower_tex_map[expected.lower()]!r} (causes black model on case-sensitive Linux).",
                            )
                        )
                    else:
                        findings.append(
                            AuditFinding(
                                code="TEXTURE_MISSING",
                                severity="ERROR",
                                path=f"Textures/{expected}",
                                message=f"BRF texture {expected!r} not found in Textures/.",
                            )
                        )

        # Inspect every .dds file in Textures/
        bump_tex_lower = {
            (m["bump"] if m["bump"].lower().endswith(".dds") else f"{m['bump']}.dds").lower()
            for m in (inv.materials.values() if inv else [])
            if m.get("bump")
        }
        for fname in sorted(actual_tex_files):
            if not fname.lower().endswith(".dds"):
                continue
            hdr = parse_dds_header(textures_dir / fname)
            if not hdr.get("valid"):
                findings.append(
                    AuditFinding(
                        code="DDS_INVALID_HEADER",
                        severity="ERROR",
                        path=f"Textures/{fname}",
                        message=str(hdr.get("error", "Malformed DDS header")),
                    )
                )
                continue
            if not (_is_power_of_two(hdr["width"]) and _is_power_of_two(hdr["height"])):
                findings.append(
                    AuditFinding(
                        code="DDS_NON_POT_DIMENSION",
                        severity="WARNING",
                        path=f"Textures/{fname}",
                        message=f"Non-power-of-two DDS dimensions {hdr['width']}x{hdr['height']} may crash or degrade OpenGL mipmaps.",
                    )
                )
            if fname.lower() in bump_tex_lower and hdr["fourcc"] not in ("DXT1", "DXT3", "DXT5"):
                findings.append(
                    AuditFinding(
                        code="DDS_NORMAL_MAP_FOURCC",
                        severity="WARNING",
                        path=f"Textures/{fname}",
                        message=f"Normal/bump map has unexpected FourCC {hdr['fourcc']!r} (expected DXT1 for blue normal or DXT3/DXT5 for green alpha normal).",
                    )
                )
            if inv is not None and fname.lower() not in referenced_dds_lower:
                findings.append(
                    AuditFinding(
                        code="DDS_ORPHAN_TEXTURE",
                        severity="WARNING",
                        path=f"Textures/{fname}",
                        message="Orphan .dds texture not referenced by any BRF (wastes 32-bit address space).",
                    )
                )

    if data_dir.is_dir():
        actual_data = {p.name for p in data_dir.iterdir() if p.is_file()}
        lower_data = {n.lower(): n for n in actual_data}
        if "font_data.xml" in lower_data and lower_data["font_data.xml"] != "font_data.xml":
            findings.append(
                AuditFinding(
                    code="FONT_XML_CASE_MISMATCH",
                    severity="ERROR",
                    path=f"Data/{lower_data['font_data.xml']}",
                    message=f"Found Data/{lower_data['font_data.xml']} instead of lowercase Data/font_data.xml.",
                )
            )

    return findings


def audit_glshaders(mod_dir: Path) -> list[AuditFinding]:
    """Enforce Section 2.3 OpenGL GLShaders/GLShadersOptimized redline and HLSL .fx boundary."""
    findings: list[AuditFinding] = []
    gl_dir = mod_dir / "GLShaders"
    opt_dir = mod_dir / "GLShadersOptimized"
    has_hlsl = any((mod_dir / fx).is_file() for fx in ("mb.fx", "postFX.fx"))

    if has_hlsl and not gl_dir.is_dir():
        findings.append(
            AuditFinding(
                code="SHADER_PORT_MISSING",
                severity="WARNING",
                path="mb.fx / postFX.fx",
                message="Mod ships custom DirectX 9 HLSL (.fx) without GLShaders/; native Linux falls back to default OpenGL shaders.",
            )
        )

    tech_xml = gl_dir / "techniques.xml"
    if tech_xml.is_file():
        if not opt_dir.is_dir():
            findings.append(
                AuditFinding(
                    code="GLSHADERS_OPTIMIZED_MISSING",
                    severity="ERROR",
                    path="GLShadersOptimized",
                    message="GLShaders/techniques.xml exists but GLShadersOptimized/ is missing (guaranteed launch crash on Linux).",
                )
            )
            return findings

        opt_files = {p.name for p in opt_dir.iterdir() if p.is_file()}
        try:
            tree = ET.parse(tech_xml)
            root = tree.getroot()
        except ET.ParseError as exc:
            findings.append(
                AuditFinding(
                    code="GLSHADERS_XML_INVALID",
                    severity="ERROR",
                    path="GLShaders/techniques.xml",
                    message=f"Failed to parse techniques.xml: {exc}",
                )
            )
            return findings

        for elem in root.iter():
            for attr in ("vs", "fs", "vertex_shader", "fragment_shader", "file"):
                val = elem.attrib.get(attr)
                if not val:
                    continue
                fname = val if val.endswith(".glsl") else f"{val}.glsl"
                if fname not in opt_files:
                    findings.append(
                        AuditFinding(
                            code="GLSHADER_FILE_MISSING",
                            severity="ERROR",
                            path=f"GLShadersOptimized/{fname}",
                            message=f"Shader {fname!r} declared in GLShaders/techniques.xml is missing from GLShadersOptimized/.",
                        )
                    )
    return findings


def audit_brf_cross_references(
    mod_dir: Path,
    inv: BrfInventory,
    base_game_dir: Path | None = None,
    base_brf_inventory: BrfInventory | None = None,
) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    allowed_meshes = set(inv.meshes)
    if base_brf_inventory is not None:
        allowed_meshes.update(base_brf_inventory.meshes)
    if base_game_dir is not None:
        allowed_meshes.update(_load_base_game_meshes(Path(base_game_dir)))

    # 1. Broken mesh references from compiled .txt tables
    for src_file, mesh_name in _extract_txt_mesh_refs(mod_dir):
        if mesh_name != "0" and mesh_name not in allowed_meshes:
            findings.append(
                AuditFinding(
                    code="BROKEN_MESH_REF",
                    severity="ERROR",
                    path=src_file,
                    message=f"{src_file} references mesh {mesh_name!r} not found in OpenBRF inventory (causes RGL ERROR: get_object failed).",
                )
            )

    # 2. Ghost materials (empty diffuse slot)
    for mat_name, meta in sorted(inv.materials.items()):
        if not meta.get("diffuse"):
            findings.append(
                AuditFinding(
                    code="GHOST_MATERIAL",
                    severity="ERROR",
                    path=f"Material:{mat_name}",
                    message=f"Material {mat_name!r} has an empty diffuse slot (ghost material).",
                )
            )

    # 3. Skinning vs shader match warning
    for mesh_name, mat_name in sorted(inv.rigged_meshes.items()):
        mat = inv.materials.get(mat_name)
        if not mat:
            continue
        shader = str(mat.get("shader", "")).lower()
        if shader and not any(hint in shader for hint in _SKINNING_SHADER_HINTS):
            findings.append(
                AuditFinding(
                    code="SKINNING_SHADER_MISMATCH",
                    severity="WARNING",
                    path=f"Mesh:{mesh_name}",
                    message=f"Rigged mesh {mesh_name!r} uses non-skinning shader {shader!r} (risk of PERFORMANCE WARNING / broken animation).",
                )
            )

    return findings


def run_static_audit(
    mod_dir: Path,
    brf_inventory: BrfInventory | None = None,
    openbrf_dump_path: Path | None = None,
    openbrf_bin: Path | None = None,
    base_game_dir: Path | None = None,
    base_brf_inventory: BrfInventory | None = None,
) -> StaticAuditReport:
    """Execute full Stage 1 static pre-flight audit and return structured report."""
    root = Path(mod_dir)
    inv = brf_inventory
    if inv is None and openbrf_dump_path is not None and openbrf_dump_path.is_file():
        inv = parse_openbrf_dump(openbrf_dump_path.read_text(encoding="utf-8", errors="replace"))
    elif inv is None and openbrf_bin is not None:
        inv = run_openbrf_dump(openbrf_bin, root)

    report = StaticAuditReport(mod_dir=str(root))
    report.findings.extend(audit_module_ini(root))
    report.findings.extend(
        audit_fonts_and_case(root, inv, base_game_dir=base_game_dir, base_brf_inventory=base_brf_inventory)
    )
    report.findings.extend(audit_glshaders(root))
    if inv is not None:
        report.findings.extend(
            audit_brf_cross_references(root, inv, base_game_dir=base_game_dir, base_brf_inventory=base_brf_inventory)
        )
    return report
