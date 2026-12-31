#!/usr/bin/env bash
# Pure Native Linux 32-bit mb_warband_linux headless entrypoint.
# Discards official mb_warband.sh / start.sh wrappers to avoid LD_LIBRARY_PATH overwrites.
set -euo pipefail

WARBAND_DIR="${WARBAND_DIR:-/opt/warband}"
WARBAND_BIN="${WARBAND_DIR}/mb_warband_linux"
WARBAND_HOME="${WARBAND_HOME:-/var/lib/warband-home}"
WARBAND_MODULE="${WARBAND_MODULE:-Native}"
WARBAND_LANG="${WARBAND_LANG:-en}"
WARBAND_PROFILE="${WARBAND_PROFILE:-logic_stress}"
DISPLAY_NUM="${DISPLAY_NUM:-99}"
CHECK_ONLY="${1:-}"

export HOME="${WARBAND_HOME}"
export SDL_AUDIODRIVER="${SDL_AUDIODRIVER:-dummy}"
export SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS="${SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS:-0}"

# Explicitly prepend 32-bit library paths instead of overwriting LD_LIBRARY_PATH
export LD_LIBRARY_PATH="${WARBAND_DIR}:/usr/lib/i386-linux-gnu:${LD_LIBRARY_PATH:-}"

mkdir -p "${WARBAND_HOME}/.mbwarband"

# Remove/quarantine bundled legacy libSDL2-2.0.so.0 (links obsolete libsndio.so.6.1)
if [[ -f "${WARBAND_DIR}/libSDL2-2.0.so.0" ]]; then
    mv -f "${WARBAND_DIR}/libSDL2-2.0.so.0" "${WARBAND_DIR}/libSDL2-2.0.so.0.bundled.disabled" || true
fi

# Ensure libGLEW.so.1.10 / libGLEW.so.2.1 symlink fallback if game dir lacks bundled GLEW
SYS_GLEW="$(ls /usr/lib/i386-linux-gnu/libGLEW.so.* 2>/dev/null | head -n 1 || true)"
if [[ -n "${SYS_GLEW}" ]]; then
    for soname in libGLEW.so.1.10 libGLEW.so.2.1; do
        if [[ ! -e "${WARBAND_DIR}/${soname}" ]]; then
            ln -sf "${SYS_GLEW}" "${WARBAND_DIR}/${soname}" 2>/dev/null || true
        fi
    done
fi

# Generate silent launcher-free configuration files ($HOME/.mbwarband/*)
python3 -m autoqa.config_gen \
    --home-dir "${WARBAND_HOME}" \
    --module "${WARBAND_MODULE}" \
    --lang "${WARBAND_LANG}" \
    --profile "${WARBAND_PROFILE}"

if [[ ! -x "${WARBAND_BIN}" ]]; then
    echo "[entrypoint] ERROR: ${WARBAND_BIN} not found or not executable. Mount GOG DRM-Free Warband 1.174 to ${WARBAND_DIR}." >&2
    exit 1
fi

# Deterministic ldd gate: assert zero missing shared objects and zero 64-bit mismatches
LDD_OUT="$(ldd "${WARBAND_BIN}" 2>&1 || true)"
if grep -qE "not found|wrong ELF class: ELFCLASS64" <<< "${LDD_OUT}"; then
    echo "[entrypoint] ERROR: 32-bit dynamic library gate failed for ${WARBAND_BIN}:" >&2
    echo "${LDD_OUT}" >&2
    exit 2
fi

if [[ "${CHECK_ONLY}" == "--check-only" ]]; then
    echo "[entrypoint] OK: 32-bit ldd gate and silent config generation passed."
    exit 0
fi

# Launch isolated Xvfb display
export DISPLAY=":${DISPLAY_NUM}"
Xvfb "${DISPLAY}" -screen 0 1280x720x24 -nolisten tcp &
XVFB_PID=$!
APP_PID=""

forward_sig() {
    if [[ -n "${APP_PID}" ]]; then
        kill -TERM "${APP_PID}" 2>/dev/null || true
    fi
}

cleanup() {
    if [[ -n "${APP_PID}" ]] && kill -0 "${APP_PID}" 2>/dev/null; then
        kill -TERM "${APP_PID}" 2>/dev/null || true
        wait "${APP_PID}" 2>/dev/null || true
    fi
    if [[ -n "${XVFB_PID}" ]]; then
        kill -TERM "${XVFB_PID}" 2>/dev/null || true
        wait "${XVFB_PID}" 2>/dev/null || true
    fi
}

trap forward_sig INT TERM
trap cleanup EXIT

sleep 1
cd "${WARBAND_DIR}"
./mb_warband_linux &
APP_PID=$!

set +e
wait "${APP_PID}"
RC=$?
set -e
exit "${RC}"
