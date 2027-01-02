#!/usr/bin/env bash
# Pure Native Linux (x86_64 + i386) mb_warband_linux headless entrypoint.
# Discards official mb_warband.sh / start.sh wrappers to avoid LD_LIBRARY_PATH overwrites.
# Supports immutable read-only /opt/warband_base mount via writable /opt/warband symlink overlay.
set -euo pipefail

WARBAND_BASE_DIR="${WARBAND_BASE_DIR:-/opt/warband_base}"
WARBAND_MOD_DIR="${WARBAND_MOD_DIR:-/opt/warband_mod}"
WARBAND_DIR="${WARBAND_DIR:-/opt/warband}"
WARBAND_HOME="${WARBAND_HOME:-${HOME:-/var/lib/warband-home}}"
WARBAND_MODULE="${WARBAND_MODULE:-Native}"
WARBAND_LANG="${WARBAND_LANG:-en}"
WARBAND_PROFILE="${WARBAND_PROFILE:-logic_stress}"
DISPLAY_NUM="${DISPLAY_NUM:-99}"
AUTOQA_SUPERVISE="${AUTOQA_SUPERVISE:-1}"
CHECK_ONLY="${1:-}"

export HOME="${WARBAND_HOME}"
export WARBAND_HOME
export WARBAND_DIR
export WARBAND_MODULE
export SDL_AUDIODRIVER="${SDL_AUDIODRIVER:-dummy}"
export SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS="${SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS:-0}"

mkdir -p "${WARBAND_HOME}/.mbwarband" "${WARBAND_DIR}"

# Assemble writable symlink view from read-only GOG base, skipping bundled legacy libSDL2-2.0.so.0
if [[ -d "${WARBAND_BASE_DIR}" && "${WARBAND_BASE_DIR}" != "${WARBAND_DIR}" ]]; then
    for entry in "${WARBAND_BASE_DIR}"/*; do
        [[ -e "${entry}" ]] || continue
        name="$(basename "${entry}")"
        if [[ "${name}" == "libSDL2-2.0.so.0" ]]; then
            continue
        fi
        if [[ "${name}" == "Modules" && -d "${entry}" ]]; then
            mkdir -p "${WARBAND_DIR}/Modules"
            for mod_entry in "${entry}"/*; do
                [[ -e "${mod_entry}" ]] || continue
                mname="$(basename "${mod_entry}")"
                ln -sfn "${mod_entry}" "${WARBAND_DIR}/Modules/${mname}"
            done
        else
            ln -sfn "${entry}" "${WARBAND_DIR}/${name}"
        fi
    done
else
    # Fallback when user mounted directly to WARBAND_DIR (writable): quarantine bundled legacy libSDL2
    if [[ -f "${WARBAND_DIR}/libSDL2-2.0.so.0" ]]; then
        mv -f "${WARBAND_DIR}/libSDL2-2.0.so.0" "${WARBAND_DIR}/libSDL2-2.0.so.0.bundled.disabled" || true
    fi
fi

# Bind casefold-backed Mod directory into Modules/${WARBAND_MODULE}
if [[ -d "${WARBAND_MOD_DIR}" ]]; then
    mkdir -p "${WARBAND_DIR}/Modules"
    ln -sfn "${WARBAND_MOD_DIR}" "${WARBAND_DIR}/Modules/${WARBAND_MODULE}"
fi

WARBAND_BIN="${WARBAND_DIR}/mb_warband_linux"
if [[ ! -x "${WARBAND_BIN}" ]]; then
    echo "[entrypoint] ERROR: ${WARBAND_BIN} not found or not executable. Mount GOG DRM-Free Warband 1.174 to ${WARBAND_BASE_DIR}." >&2
    exit 1
fi

# Auto-detect ELF bitness (GOG 1.174 Linux binary is 64-bit x86_64; older builds may be 32-bit i386)
WARBAND_BITS="$(python3 -c 'import sys; d=open(sys.argv[1],"rb").read(5); print(64 if len(d)>=5 and d[4]==2 else 32)' "${WARBAND_BIN}")"
if [[ "${WARBAND_BITS}" == "64" ]]; then
    SYS_LIBDIR="/usr/lib/x86_64-linux-gnu"
else
    SYS_LIBDIR="/usr/lib/i386-linux-gnu"
fi

# Explicitly prepend matching-arch library path instead of overwriting LD_LIBRARY_PATH
export LD_LIBRARY_PATH="${WARBAND_DIR}:${SYS_LIBDIR}:${LD_LIBRARY_PATH:-}"

# Ensure libGLEW.so.1.10 / libGLEW.so.2.1 symlink fallback in writable WARBAND_DIR
SYS_GLEW="$(ls "${SYS_LIBDIR}"/libGLEW.so.* 2>/dev/null | head -n 1 || true)"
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

# Deterministic ldd gate: assert zero missing shared objects and zero ELF class mismatches
LDD_OUT="$(ldd "${WARBAND_BIN}" 2>&1 || true)"
if grep -qE "not found|wrong ELF class: ELFCLASS64|wrong ELF class: ELFCLASS32" <<< "${LDD_OUT}"; then
    echo "[entrypoint] ERROR: ${WARBAND_BITS}-bit dynamic library gate failed for ${WARBAND_BIN}:" >&2
    echo "${LDD_OUT}" >&2
    exit 2
fi

if [[ "${CHECK_ONLY}" == "--check-only" ]]; then
    echo "[entrypoint] OK: ${WARBAND_BITS}-bit ldd gate and silent config generation passed."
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
if [[ "${AUTOQA_SUPERVISE}" == "1" ]]; then
    export AUTOQA_USE_VGL=0
    python3 -m autoqa.runner &
else
    ./mb_warband_linux &
fi
APP_PID=$!

set +e
wait "${APP_PID}"
RC=$?
set -e
exit "${RC}"
