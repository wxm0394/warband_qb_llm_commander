#!/usr/bin/env bash
# One-click launcher for Pure Native Linux Warband AutoQA + Quick Battle LLM Commander.
# Automates: .env bootstrap, host video/render GID auto-detection, preflight check,
# Docker Compose stack (gpu-studio / stress) or local Python IPC+Gateway mode,
# optional Quick Battle LLM Gateway (8080), and optional unattended autoplay session.
#
# Usage:
#   ./scripts/up.sh                              # Launch full GPU studio stack (default)
#   ./scripts/up.sh --mode stress                # Launch CPU-only 365-day logic stress stack
#   ./scripts/up.sh --mode local                 # Launch local Python IPC (8090) + Gateway (8080)
#   ./scripts/up.sh --with-gateway --with-autoplay
#   ./scripts/up.sh --api-base https://.../v1 --api-key sk-... --model gpt-4o-mini
#   ./scripts/up.sh --status                     # Check stack & API health
#   ./scripts/up.sh --down                       # Stop all containers and local background services
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${REPO_ROOT}/.env"
COMPOSE_FILE="${REPO_ROOT}/docker-compose.autoqa.yml"

MODE="gpu-studio"
ACTION="up"
WITH_GATEWAY=0
WITH_AUTOPLAY=0
SKIP_PREFLIGHT=0
NO_BUILD=0

# Optional CLI overrides written into/exported over .env
CLI_BASE_DIR=""
CLI_MOD_DIR=""
CLI_MODULE=""
CLI_API_BASE=""
CLI_API_KEY=""
CLI_MODEL=""
CLI_VLM_MODEL=""
CLI_SLOT=0

usage() {
    cat << 'USAGE'
One-click launcher for Warband AutoQA + LLM Commander

Options:
  --mode <gpu-studio|stress|local>  Execution mode (default: gpu-studio)
  --with-gateway                    Also start Quick Battle LLM Gateway on 127.0.0.1:8080
  --with-autoplay                   Trigger unattended main-menu load & session recorder after startup
  --slot <0-8>                      Save slot index for --with-autoplay (default: 0)
  --skip-preflight                  Skip scripts/preflight_gpu_host.sh
  --no-build                        Skip docker compose --build
  --base-dir <path>                 Override WARBAND_BASE_DIR (GOG 1.171/1.174 base)
  --mod-dir <path>                  Override WARBAND_CASEFOLD_MOD_DIR
  --mod <name>                      Override WARBAND_MODULE (default: Native)
  --api-base <url>                  Override OpenAI-compatible API Base URL
  --api-key <key>                   Override API Key
  --model <name>                    Override LLM model (Coding Agent & Quick Battle Gateway)
  --vlm-model <name>                Override VLM model (Stage 3 visual inspector)
  --status                          Show container status and live 8090/8080 API health
  --down                            Stop all containers and local background services
  -h, --help                        Show this help message
USAGE
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode) MODE="$2"; shift 2 ;;
        --with-gateway) WITH_GATEWAY=1; shift ;;
        --with-autoplay) WITH_AUTOPLAY=1; shift ;;
        --slot) CLI_SLOT="$2"; shift 2 ;;
        --skip-preflight) SKIP_PREFLIGHT=1; shift ;;
        --no-build) NO_BUILD=1; shift ;;
        --base-dir) CLI_BASE_DIR="$2"; shift 2 ;;
        --mod-dir) CLI_MOD_DIR="$2"; shift 2 ;;
        --mod) CLI_MODULE="$2"; shift 2 ;;
        --api-base) CLI_API_BASE="$2"; shift 2 ;;
        --api-key) CLI_API_KEY="$2"; shift 2 ;;
        --model) CLI_MODEL="$2"; shift 2 ;;
        --vlm-model) CLI_VLM_MODEL="$2"; shift 2 ;;
        --status) ACTION="status"; shift ;;
        --down) ACTION="down"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "[up] Unknown argument: $1" >&2; usage; exit 2 ;;
    esac
done

case "${MODE}" in
    gpu-studio|stress|local) ;;
    *) echo "[up] Invalid --mode '${MODE}'. Must be gpu-studio, stress, or local." >&2; exit 2 ;;
esac

# 1. Bootstrap .env from .env.example if missing
if [[ ! -f "${ENV_FILE}" && -f "${REPO_ROOT}/.env.example" ]]; then
    cp "${REPO_ROOT}/.env.example" "${ENV_FILE}"
    echo "[up] Created ${ENV_FILE} from .env.example"
fi

if [[ -f "${ENV_FILE}" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "${ENV_FILE}"
    set +a
fi

# Apply CLI overrides
[[ -n "${CLI_BASE_DIR}" ]] && export WARBAND_BASE_DIR="${CLI_BASE_DIR}"
[[ -n "${CLI_MOD_DIR}" ]] && export WARBAND_CASEFOLD_MOD_DIR="${CLI_MOD_DIR}"
[[ -n "${CLI_MODULE}" ]] && export WARBAND_MODULE="${CLI_MODULE}"
[[ -n "${CLI_API_BASE}" ]] && export AUTOQA_LLM_BASE_URL="${CLI_API_BASE}"
[[ -n "${CLI_API_KEY}" ]] && export AUTOQA_LLM_API_KEY="${CLI_API_KEY}"
[[ -n "${CLI_MODEL}" ]] && export AUTOQA_LLM_MODEL="${CLI_MODEL}"
[[ -n "${CLI_VLM_MODEL}" ]] && export AUTOQA_VLM_MODEL="${CLI_VLM_MODEL}"

export WARBAND_MODULE="${WARBAND_MODULE:-Native}"
export AUTOQA_IPC_PORT="${AUTOQA_IPC_PORT:-8090}"
export AUTOQA_ARTIFACTS_DIR="${AUTOQA_ARTIFACTS_DIR:-${REPO_ROOT}/artifacts}"
export WB_LLM_HOST="${WB_LLM_HOST:-127.0.0.1}"
export WB_LLM_PORT="${WB_LLM_PORT:-8080}"
export WB_LLM_BASE_URL="${WB_LLM_BASE_URL:-${AUTOQA_LLM_BASE_URL:-https://api.openai.com/v1}}"
export WB_LLM_API_KEY="${WB_LLM_API_KEY:-${AUTOQA_LLM_API_KEY:-}}"
export WB_LLM_MODEL="${WB_LLM_MODEL:-${AUTOQA_LLM_MODEL:-gpt-4o-mini}}"

# Auto-detect host numeric video/render GIDs for /dev/dri access inside GPU container
if [[ -z "${VIDEO_GID:-}" ]] && command -v getent >/dev/null 2>&1; then
    VIDEO_GID="$(getent group video 2>/dev/null | cut -d: -f3 || true)"
    [[ -n "${VIDEO_GID}" ]] && export VIDEO_GID
fi
if [[ -z "${RENDER_GID:-}" ]] && command -v getent >/dev/null 2>&1; then
    RENDER_GID="$(getent group render 2>/dev/null | cut -d: -f3 || true)"
    [[ -n "${RENDER_GID}" ]] && export RENDER_GID
fi

PID_DIR="${AUTOQA_ARTIFACTS_DIR}/pids"
LOG_DIR="${AUTOQA_ARTIFACTS_DIR}/logs"
mkdir -p "${PID_DIR}" "${LOG_DIR}"

stop_pidfile() {
    local name="$1"
    local pidfile="${PID_DIR}/${name}.pid"
    if [[ -f "${pidfile}" ]]; then
        local pid
        pid="$(cat "${pidfile}" 2>/dev/null || true)"
        if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
            echo "[up] Stopping local ${name} (PID ${pid})..."
            kill "${pid}" 2>/dev/null || true
            sleep 0.5
            kill -0 "${pid}" 2>/dev/null && kill -9 "${pid}" 2>/dev/null || true
        fi
        rm -f "${pidfile}"
    fi
}

wait_http_ok() {
    local url="$1"
    local label="$2"
    local retries="${3:-30}"
    for _ in $(seq 1 "${retries}"); do
        if python3 -c "import urllib.request; urllib.request.urlopen('${url}', timeout=2)" >/dev/null 2>&1; then
            echo "[up] Ready: ${label} (${url})"
            return 0
        fi
        sleep 1
    done
    echo "[up] WARNING: Timed out waiting for ${label} at ${url}" >&2
    return 1
}

start_gateway_bg() {
    stop_pidfile "gateway"
    echo "[up] Starting Quick Battle LLM Gateway on http://${WB_LLM_HOST}:${WB_LLM_PORT}..."
    (
        cd "${REPO_ROOT}"
        nohup python3 -m uvicorn gateway.app:app --host "${WB_LLM_HOST}" --port "${WB_LLM_PORT}"             >"${LOG_DIR}/gateway.log" 2>&1 &
        echo $! > "${PID_DIR}/gateway.pid"
    )
    wait_http_ok "http://${WB_LLM_HOST}:${WB_LLM_PORT}/health" "LLM Gateway" 15 || true
}

start_local_ipc_bg() {
    stop_pidfile "ipc_controller"
    echo "[up] Starting local AutoQA IPC Controller on http://127.0.0.1:${AUTOQA_IPC_PORT}..."
    (
        cd "${REPO_ROOT}"
        nohup python3 -m autoqa.ipc_controller >"${LOG_DIR}/ipc_controller.log" 2>&1 &
        echo $! > "${PID_DIR}/ipc_controller.pid"
    )
    wait_http_ok "http://127.0.0.1:${AUTOQA_IPC_PORT}/status" "AutoQA IPC" 15 || true
}

if [[ "${ACTION}" == "down" ]]; then
    stop_pidfile "gateway"
    stop_pidfile "ipc_controller"
    if command -v docker >/dev/null 2>&1 && [[ -f "${COMPOSE_FILE}" ]]; then
        docker compose -f "${COMPOSE_FILE}" --profile stress --profile gpu-studio --profile static-audit down --remove-orphans || true
    fi
    echo "[up] All services stopped."
    exit 0
fi

if [[ "${ACTION}" == "status" ]]; then
    echo "=== Docker Compose Containers ==="
    if command -v docker >/dev/null 2>&1 && [[ -f "${COMPOSE_FILE}" ]]; then
        docker compose -f "${COMPOSE_FILE}" --profile stress --profile gpu-studio ps || true
    fi
    echo "=== AutoQA IPC (http://127.0.0.1:${AUTOQA_IPC_PORT}/status) ==="
    python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:${AUTOQA_IPC_PORT}/status', timeout=2).read().decode())" 2>/dev/null || echo "(offline)"
    echo "=== Quick Battle LLM Gateway (http://${WB_LLM_HOST}:${WB_LLM_PORT}/health) ==="
    python3 -c "import urllib.request; print(urllib.request.urlopen('http://${WB_LLM_HOST}:${WB_LLM_PORT}/health', timeout=2).read().decode())" 2>/dev/null || echo "(offline)"
    exit 0
fi

# ACTION == up
if [[ "${MODE}" == "local" ]]; then
    start_local_ipc_bg
    start_gateway_bg
    echo ""
    echo "[up] Local control plane is live:"
    echo "  - AutoQA IPC:   http://127.0.0.1:${AUTOQA_IPC_PORT}/status"
    echo "  - LLM Gateway:  http://${WB_LLM_HOST}:${WB_LLM_PORT}/health"
    echo "  - Logs:         ${LOG_DIR}/"
    echo "  - Stop all:     ./scripts/up.sh --down"
    exit 0
fi

# Docker Compose modes: gpu-studio | stress
if [[ "${SKIP_PREFLIGHT}" != "1" && "${MODE}" == "gpu-studio" ]]; then
    "${REPO_ROOT}/scripts/preflight_gpu_host.sh"
fi

BUILD_FLAG="--build"
[[ "${NO_BUILD}" == "1" ]] && BUILD_FLAG=""

echo "[up] Launching Docker Compose stack (profile=${MODE}, module=${WARBAND_MODULE}, ipc_port=${AUTOQA_IPC_PORT})..."
# shellcheck disable=SC2086
docker compose -f "${COMPOSE_FILE}" --profile "${MODE}" up -d ${BUILD_FLAG}

wait_http_ok "http://127.0.0.1:${AUTOQA_IPC_PORT}/status" "AutoQA IPC" 30 || true

if [[ "${WITH_GATEWAY}" == "1" ]]; then
    start_gateway_bg
fi

if [[ "${WITH_AUTOPLAY}" == "1" ]]; then
    SESSION_DIR="${AUTOQA_ARTIFACTS_DIR}/session_$(date +%Y%m%d_%H%M%S)"
    echo "[up] Running unattended autoplay session -> ${SESSION_DIR}"
    python3 -m autoqa.cli autoplay-session         --mod "${WARBAND_MODULE}"         --session-dir "${SESSION_DIR}"         --ipc-url "http://127.0.0.1:${AUTOQA_IPC_PORT}"         --slot "${CLI_SLOT}"
fi

echo ""
echo "[up] Stack is up (mode=${MODE}):"
echo "  - AutoQA IPC:   http://127.0.0.1:${AUTOQA_IPC_PORT}/status"
if [[ "${WITH_GATEWAY}" == "1" ]]; then
    echo "  - LLM Gateway:  http://${WB_LLM_HOST}:${WB_LLM_PORT}/health"
fi
echo "  - Artifacts:    ${AUTOQA_ARTIFACTS_DIR}"
echo "  - Check health: ./scripts/up.sh --status"
echo "  - Stop all:     ./scripts/up.sh --down"
