#!/usr/bin/env bash
# Host preflight check before launching all 4 AutoQA stages on a Linux GPU host.
# Verifies x86_64 arch, Docker Compose v2, /dev/dri render node, GOG base binary,
# casefold storage mount, and runs --check-only inside the warband-gpu-egl container.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

_CLI_WARBAND_BASE_DIR="${WARBAND_BASE_DIR:-}"
_CLI_WARBAND_CASEFOLD_MOD_DIR="${WARBAND_CASEFOLD_MOD_DIR:-}"
_CLI_WARBAND_MODULE="${WARBAND_MODULE:-}"
_CLI_VAAPI_DEVICE="${VAAPI_DEVICE:-}"

if [[ -f "${REPO_ROOT}/.env" ]]; then
    # shellcheck disable=SC1091
    source "${REPO_ROOT}/.env"
fi

[[ -n "${_CLI_WARBAND_BASE_DIR}" ]] && WARBAND_BASE_DIR="${_CLI_WARBAND_BASE_DIR}"
[[ -n "${_CLI_WARBAND_CASEFOLD_MOD_DIR}" ]] && WARBAND_CASEFOLD_MOD_DIR="${_CLI_WARBAND_CASEFOLD_MOD_DIR}"
[[ -n "${_CLI_WARBAND_MODULE}" ]] && WARBAND_MODULE="${_CLI_WARBAND_MODULE}"
[[ -n "${_CLI_VAAPI_DEVICE}" ]] && VAAPI_DEVICE="${_CLI_VAAPI_DEVICE}"
export WARBAND_BASE_DIR WARBAND_CASEFOLD_MOD_DIR WARBAND_MODULE VAAPI_DEVICE

WARBAND_BASE_DIR="${WARBAND_BASE_DIR:-/opt/warband_gog_base}"
WARBAND_CASEFOLD_MOD_DIR="${WARBAND_CASEFOLD_MOD_DIR:-/mnt/warband_casefold/mod}"
VAAPI_DEVICE="${VAAPI_DEVICE:-/dev/dri/renderD128}"
SKIP_CONTAINER_CHECK="${SKIP_CONTAINER_CHECK:-0}"
PREFLIGHT_PROJECT="autoqa_preflight_$$"
PREFLIGHT_IPC_PORT="${PREFLIGHT_IPC_PORT:-18090}"

cleanup_preflight() {
    docker compose -p "${PREFLIGHT_PROJECT}" -f "${REPO_ROOT}/docker-compose.autoqa.yml" --profile gpu-studio down --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup_preflight EXIT

echo "[preflight] 1/5 Checking CPU architecture..."
ARCH="$(uname -m)"
if [[ "${ARCH}" != "x86_64" ]]; then
    echo "[preflight] FAIL: mb_warband_linux requires x86_64 (found ${ARCH})." >&2
    exit 1
fi

echo "[preflight] 2/5 Checking Docker Compose v2..."
docker compose version >/dev/null

echo "[preflight] 3/5 Checking GPU render node (${VAAPI_DEVICE})..."
if [[ ! -e "${VAAPI_DEVICE}" ]]; then
    echo "[preflight] WARN: ${VAAPI_DEVICE} not found; Stage 3 GPU studio requires /dev/dri/renderD*." >&2
else
    ls -l "${VAAPI_DEVICE}"
fi

echo "[preflight] 4/5 Checking GOG base binary & casefold mod mount..."
if [[ ! -x "${WARBAND_BASE_DIR}/mb_warband_linux" ]]; then
    echo "[preflight] FAIL: ${WARBAND_BASE_DIR}/mb_warband_linux not found or not executable." >&2
    exit 2
fi
if [[ ! -d "${WARBAND_CASEFOLD_MOD_DIR}" ]]; then
    echo "[preflight] FAIL: Casefold mod directory ${WARBAND_CASEFOLD_MOD_DIR} missing. Run scripts/setup_casefold_storage.sh first." >&2
    exit 3
fi

if [[ "${SKIP_CONTAINER_CHECK}" != "1" ]]; then
    echo "[preflight] 5/5 Building and running --check-only gate on warband-studio-gpu..."
    docker compose -p "${PREFLIGHT_PROJECT}" -f "${REPO_ROOT}/docker-compose.autoqa.yml" --profile gpu-studio build warband-studio-gpu
    AUTOQA_IPC_PORT="${PREFLIGHT_IPC_PORT}" docker compose -p "${PREFLIGHT_PROJECT}" -f "${REPO_ROOT}/docker-compose.autoqa.yml" --profile gpu-studio run --rm warband-studio-gpu --check-only
fi

echo "[preflight] PASS: Linux GPU host is ready for Stages 1-4."
