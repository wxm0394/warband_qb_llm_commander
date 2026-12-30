"""Three-stage hybrid visual bug detection funnel (CV / OCR / VLM).

Implements Blueprint Section 6.2:
- Stage 1 (Zero-token deterministic pixel filter):
  * `BLACK_SCREEN` (full-frame mean luma < 4)
  * `BLACK_SILHOUETTE` (case-mismatch/ghost-material pure-black foreground object)
  * `ABNORMAL_SKY_GROUND` (uniform neon-green/grey sky or pure-white ground band)
  * `FONT_YELLOW_BLOCK` (native Linux `font.dds` SOIL corruption yellow mosaic blocks)
  * `FRAME_FREEZE` (consecutive frame mean abs diff < 0.5)
- Stage 2 (Independent OCR text channel):
  * Red-channel extraction on bottom-left message ROI (`OCR_SCRIPT_ERROR`, `OCR_MISSING_FILE`)
  * Blank textless menu/dialog ROI detection (`OCR_BLANK_MENU`)
- Stage 3 (VLM high-recall candidate verifier):
  * Multi-view consensus gate: geometric defects (clipping, normal flip, UV stretch,
    floating parts) are upgraded to `HIGH_CONFIDENCE` only when confirmed in `>= 2` views.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx
import numpy as np

from .studio_capture import STUDIO_VIEWS

logger = logging.getLogger(__name__)

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    cv2 = None


def has_opencv() -> bool:
    return cv2 is not None


@dataclass(frozen=True)
class VisualFinding:
    stage: int  # 1=CV, 2=OCR, 3=VLM
    code: str
    severity: str  # "HIGH_CONFIDENCE" | "CANDIDATE_LOW_CONFIDENCE"
    message: str
    metrics: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Stage 1: Deterministic Zero-Token Pixel Filter
# ---------------------------------------------------------------------------
def analyze_frame_pixels(
    rgb: np.ndarray,
    prev_rgb: np.ndarray | None = None,
    studio_mode: bool = False,
) -> list[VisualFinding]:
    """Run millisecond pixel-level hard-defect detectors on an RGB HxWx3 uint8 frame."""
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError(f"Expected HxWx3 RGB array, got shape {rgb.shape}")

    findings: list[VisualFinding] = []
    h, w, _ = rgb.shape
    f_rgb = rgb.astype(np.float32)
    if cv2 is not None:
        luma = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    else:
        luma = 0.299 * f_rgb[:, :, 0] + 0.587 * f_rgb[:, :, 1] + 0.114 * f_rgb[:, :, 2]

    # 1. Full black screen
    mean_luma = float(np.mean(luma))
    if mean_luma < 4.0:
        findings.append(
            VisualFinding(
                stage=1,
                code="BLACK_SCREEN",
                severity="HIGH_CONFIDENCE",
                message=f"Full-frame black screen detected (mean_luma={mean_luma:.2f}).",
                metrics={"mean_luma": round(mean_luma, 3)},
            )
        )
        return findings

    # 2. Pure-black foreground silhouette (typical Linux case-mismatch or ghost material)
    cy0, cy1 = int(h * 0.20), int(h * 0.85)
    cx0, cx1 = int(w * 0.25), int(w * 0.75)
    center_luma = luma[cy0:cy1, cx0:cx1]
    border_luma = float(np.mean(np.concatenate([luma[: int(h * 0.1), :].ravel(), luma[:, : int(w * 0.1)].ravel()])))
    near_black_ratio = float(np.mean(center_luma < 8.0))
    if (studio_mode or border_luma > 40.0) and near_black_ratio > 0.25:
        findings.append(
            VisualFinding(
                stage=1,
                code="BLACK_SILHOUETTE",
                severity="HIGH_CONFIDENCE",
                message=f"Pure-black foreground silhouette detected (near_black_ratio={near_black_ratio:.2%}).",
                metrics={"near_black_ratio": round(near_black_ratio, 4), "border_luma": round(border_luma, 2)},
            )
        )

    # 3. Abnormal sky/ground band (pure-green sky or pure-white ground HDR/shadow bug)
    sky_band = f_rgb[: int(h * 0.25), :, :]
    ground_band = f_rgb[int(h * 0.75) :, :, :]
    green_sky_ratio = float(
        np.mean((sky_band[:, :, 1] > 170.0) & (sky_band[:, :, 0] < 80.0) & (sky_band[:, :, 2] < 80.0))
    )
    white_ground_ratio = float(
        np.mean((ground_band[:, :, 0] > 245.0) & (ground_band[:, :, 1] > 245.0) & (ground_band[:, :, 2] > 245.0))
    )
    if green_sky_ratio > 0.50 or white_ground_ratio > 0.70:
        findings.append(
            VisualFinding(
                stage=1,
                code="ABNORMAL_SKY_GROUND",
                severity="HIGH_CONFIDENCE",
                message=(
                    f"Abnormal sky/ground rendering detected "
                    f"(green_sky={green_sky_ratio:.2%}, white_ground={white_ground_ratio:.2%})."
                ),
                metrics={"green_sky_ratio": round(green_sky_ratio, 4), "white_ground_ratio": round(white_ground_ratio, 4)},
            )
        )

    # 4. Yellow mosaic block corruption (native Linux font.dds SOIL load failure)
    # Require bright pure yellow with high saturation so desert/wheat warm tones do not false-positive.
    max_c = np.max(f_rgb, axis=2)
    min_c = np.min(f_rgb, axis=2)
    sat = np.where(max_c > 0.0, (max_c - min_c) / np.maximum(max_c, 1e-6), 0.0)
    yellow_mask = (
        (f_rgb[:, :, 0] >= 220.0)
        & (f_rgb[:, :, 1] >= 210.0)
        & (f_rgb[:, :, 2] <= 60.0)
        & (sat >= 0.70)
    )
    yellow_ratio = float(np.mean(yellow_mask))
    if yellow_ratio > 0.08:
        findings.append(
            VisualFinding(
                stage=1,
                code="FONT_YELLOW_BLOCK",
                severity="HIGH_CONFIDENCE",
                message=f"High-saturation yellow block region detected ({yellow_ratio:.2%}; likely font.dds corruption).",
                metrics={"yellow_ratio": round(yellow_ratio, 4)},
            )
        )

    # 5. Frame freeze check
    if prev_rgb is not None and prev_rgb.shape == rgb.shape:
        mad = float(np.mean(np.abs(f_rgb - prev_rgb.astype(np.float32))))
        if mad < 0.5:
            findings.append(
                VisualFinding(
                    stage=1,
                    code="FRAME_FREEZE",
                    severity="HIGH_CONFIDENCE",
                    message=f"Consecutive frames frozen (mean_abs_diff={mad:.4f}).",
                    metrics={"mean_abs_diff": round(mad, 5)},
                )
            )

    return findings


# ---------------------------------------------------------------------------
# Stage 2: Independent HUD / Menu OCR Channel
# ---------------------------------------------------------------------------
def extract_red_text_mask(rgb: np.ndarray) -> np.ndarray:
    """Isolate Warband red-text SCRIPT ERROR / missing-file HUD log lines from bottom-left ROI."""
    h, w, _ = rgb.shape
    roi = rgb[int(h * 0.55) :, : int(w * 0.55), :].astype(np.int16)
    red_dominance = roi[:, :, 0] - np.maximum(roi[:, :, 1], roi[:, :, 2])
    mask = ((roi[:, :, 0] > 150) & (red_dominance > 70)).astype(np.uint8) * 255
    return mask


def _default_tesseract_ocr(img_arr: np.ndarray) -> str:
    try:
        import pytesseract
        from PIL import Image
    except ImportError as exc:
        logger.warning(
            "OCR skipped: pytesseract or Pillow is not installed (%s). Install optional extra `.[vision]`.",
            exc,
        )
        return ""

    if img_arr.ndim == 2:
        # Invert binary red_mask (black text on white background) and 2x nearest-neighbor upscale for Tesseract
        prepared = (255 - img_arr).astype(np.uint8)
        pil_img = Image.fromarray(prepared)
        pil_img = pil_img.resize((pil_img.width * 2, pil_img.height * 2), Image.Resampling.NEAREST)
    else:
        pil_img = Image.fromarray(img_arr)

    try:
        return str(pytesseract.image_to_string(pil_img, lang="eng"))
    except (FileNotFoundError, pytesseract.TesseractNotFoundError) as exc:
        logger.warning(
            "OCR skipped: tesseract binary not found (%s). Install system package `tesseract-ocr`.",
            exc,
        )
        return ""


def run_hud_ocr_check(
    rgb: np.ndarray,
    expect_menu_text: bool = False,
    ocr_fn: Callable[[np.ndarray], str] | None = None,
) -> list[VisualFinding]:
    """Run independent OCR on bottom-left red-text log ROI and optional menu/dialog ROI."""
    runner = ocr_fn or _default_tesseract_ocr
    findings: list[VisualFinding] = []

    red_mask = extract_red_text_mask(rgb)
    if int(np.count_nonzero(red_mask)) > 20:
        text = runner(red_mask)
        if re.search(r"SCRIPT\s+ERROR|OPCODE|ILLEGAL\s+LVALUE", text, re.IGNORECASE):
            findings.append(
                VisualFinding(
                    stage=2,
                    code="OCR_SCRIPT_ERROR",
                    severity="HIGH_CONFIDENCE",
                    message=f"On-screen red SCRIPT ERROR detected via OCR: {text.strip()[:160]}",
                    metrics={"ocr_text": text.strip()[:300]},
                )
            )
        if re.search(r"UNABLE\s+TO\s+OPEN|MISSING|GET_OBJECT\s+FAILED", text, re.IGNORECASE):
            findings.append(
                VisualFinding(
                    stage=2,
                    code="OCR_MISSING_FILE",
                    severity="HIGH_CONFIDENCE",
                    message=f"On-screen missing asset/file alert detected via OCR: {text.strip()[:160]}",
                    metrics={"ocr_text": text.strip()[:300]},
                )
            )

    if expect_menu_text:
        h, w, _ = rgb.shape
        menu_roi = rgb[int(h * 0.2) : int(h * 0.85), int(w * 0.2) : int(w * 0.8), :]
        menu_text = runner(menu_roi).strip()
        if len(menu_text) < 3:
            findings.append(
                VisualFinding(
                    stage=2,
                    code="OCR_BLANK_MENU",
                    severity="HIGH_CONFIDENCE",
                    message="Menu/dialog screen contains no readable text (likely native Linux font.dds failure).",
                    metrics={"ocr_text": menu_text},
                )
            )

    return findings


# ---------------------------------------------------------------------------
# Stage 3: VLM Candidate Verifier with >= 2 Multi-View Consensus Gate
# ---------------------------------------------------------------------------
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_VALID_STUDIO_VIEWS = set(STUDIO_VIEWS)


def _extract_first_json_object(text: str) -> dict[str, Any] | None:
    cleaned = _THINK_BLOCK_RE.sub("", text).strip()
    m = _JSON_FENCE_RE.search(cleaned)
    candidates = [m.group(1), cleaned] if m else [cleaned]

    decoder = json.JSONDecoder()
    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
        for idx, ch in enumerate(cand):
            if ch != "{":
                continue
            try:
                obj, _ = decoder.raw_decode(cand, idx)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    return None


def parse_vlm_defects_response(raw_text: str) -> list[VisualFinding]:
    """Parse VLM JSON defect list and enforce >= 2 distinct studio views consensus for HIGH_CONFIDENCE."""
    data = _extract_first_json_object(raw_text)
    if data is None:
        return [
            VisualFinding(
                stage=3,
                code="VLM_PARSE_ERROR",
                severity="CANDIDATE_LOW_CONFIDENCE",
                message="Failed to parse VLM JSON response; degraded to low-confidence warning.",
                metrics={"raw_excerpt": raw_text.strip()[:200]},
            )
        ]

    raw_defects = data.get("defects", [])
    if not isinstance(raw_defects, list):
        return [
            VisualFinding(
                stage=3,
                code="VLM_PARSE_ERROR",
                severity="CANDIDATE_LOW_CONFIDENCE",
                message="VLM JSON 'defects' field is not a list; degraded to low-confidence warning.",
                metrics={"raw_excerpt": raw_text.strip()[:200]},
            )
        ]

    findings: list[VisualFinding] = []
    for item in raw_defects:
        if not isinstance(item, dict):
            continue
        defect_type = str(item.get("type", "VISUAL_DEFECT")).upper()
        views = item.get("confirmed_views", [])
        if isinstance(views, list):
            distinct_views = {str(v).strip().lower() for v in views} & _VALID_STUDIO_VIEWS
        else:
            distinct_views = set()
        view_count = len(distinct_views)
        severity = "HIGH_CONFIDENCE" if view_count >= 2 else "CANDIDATE_LOW_CONFIDENCE"
        findings.append(
            VisualFinding(
                stage=3,
                code=f"VLM_{defect_type}",
                severity=severity,
                message=str(item.get("description", defect_type)),
                metrics={"confirmed_views": sorted(distinct_views), "view_count": view_count},
            )
        )
    return findings


class VlmCandidateVerifier:
    """Calls an OpenAI-compatible multimodal VLM only on studio contact sheets or Stage 1/2 hits."""

    SYSTEM_PROMPT = (
        "You are a 3D game QA visual inspector for Mount & Blade: Warband studio 4-view renders "
        "(FRONT, SIDE, BACK, CLOSEUP). Identify only concrete rendering defects: CLIPPING, "
        "NORMAL_FLIP, UV_STRETCH, FLOATING_PART, MISSING_TEXTURE. Return strict JSON: "
        '{"defects":[{"type":"CLIPPING","confirmed_views":["front","side"],"description":"..."}]}'
    )

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.transport = transport

    async def inspect_image(self, image_path: Path, asset_label: str = "") -> list[VisualFinding]:
        b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Inspect asset {asset_label or image_path.name} across all 4 views."},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    ],
                },
            ],
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=self.timeout_s, transport=self.transport) as client:
            resp = await client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
        return parse_vlm_defects_response(content)
