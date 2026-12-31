#!/usr/bin/env bash
# Pure Native Linux 32-bit GPU Studio & 3D Stress Entrypoint (Xvfb + 32-bit VirtualGL EGL).
# Supports immutable read-only /opt/warband_base mount via writable /opt/warband symlink overlay.
set -euo pipefail

WARBAND_BASE_DIR="${WARBAND_BASE_DIR:-/opt/warband_base}"
WARBAND_MOD_DIR="${WARBAND_MOD_DIR:-/opt/warband_mod}"
WARBAND_DIR="${WARBAND_DIR:-/opt/warband}"
WARBAND_HOME="${WARBAND_HOME:-${HOME:-/var/lib/warband-home}}"
WARBAND_MODULE="${WARBAND_MODULE:-Native}"
WARBAND_LANG="${WARBAND_LANG:-en}"
WARBAND_PROFILE="${WARBAND_PROFILE:-studio_visual}"
DISPLAY_NUM="${DISPLAY_NUM:-99}"
VGL_DISPLAY="${VGL_DISPLAY:-egl}"
VAAPI_DEVICE="${VAAPI_DEVICE:-/dev/dri/renderD128}"
AUTOQA_RECORD_VIDEO="${AUTOQA_RECORD_VIDEO:-0}"
AUTOQA_SUPERVISE="${AUTOQA_SUPERVISE:-1}"
RECORD_OUT="${RECORD_OUT:-/var/lib/autoqa-artifacts/rolling_capture.mp4}"
CHECK_ONLY="${1:-}"

export HOME="${WARBAND_HOME}"
export WARBAND_HOME
export WARBAND_DIR
export WARBAND_MODULE
export VGL_DISPLAY
export SDL_AUDIODRIVER="${SDL_AUDIODRIVER:-dummy}"
export SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS="${SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS:-0}"
export LD_LIBRARY_PATH="${WARBAND_DIR}:/usr/lib/i386-linux-gnu:${LD_LIBRARY_PATH:-}"

mkdir -p "${WARBAND_HOME}/.mbwarband" "${WARBAND_DIR}" "$(dirname "${RECORD_OUT}")"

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
    if [[ -f "${WARBAND_DIR}/libSDL2-2.0.so.0" ]]; then
        mv -f "${WARBAND_DIR}/libSDL2-2.0.so.0" "${WARBAND_DIR}/libSDL2-2.0.so.0.bundled.disabled" || true
    fi
fi

# Bind casefold-backed Mod directory into Modules/${WARBAND_MODULE}
if [[ -d "${WARBAND_MOD_DIR}" ]]; then
    mkdir -p "${WARBAND_DIR}/Modules"
    ln -sfn "${WARBAND_MOD_DIR}" "${WARBAND_DIR}/Modules/${WARBAND_MODULE}"
fi

# Ensure libGLEW.so.1.10 / libGLEW.so.2.1 symlink fallback in writable WARBAND_DIR
SYS_GLEW="$(ls /usr/lib/i386-linux-gnu/libGLEW.so.* 2>/dev/null | head -n 1 || true)"
if [[ -n "${SYS_GLEW}" ]]; then
    for soname in libGLEW.so.1.10 libGLEW.so.2.1; do
        if [[ ! -e "${WARBAND_DIR}/${soname}" ]]; then
            ln -sf "${SYS_GLEW}" "${WARBAND_DIR}/${soname}" 2>/dev/null || true
        fi
    done
fi

# Generate studio_visual silent config (texture_detail=100, ambient shadows enabled)
python3 -m autoqa.config_gen \
    --home-dir "${WARBAND_HOME}" \
    --module "${WARBAND_MODULE}" \
    --lang "${WARBAND_LANG}" \
    --profile "${WARBAND_PROFILE}"

# Verify 32-bit VirtualGL faker and GPU render node availability
if ! find /usr/lib /usr/lib32 /usr/lib/i386-linux-gnu -name "libvglfaker.so" 2>/dev/null | grep -q .; then
    echo "[gpu-entrypoint] ERROR: 32-bit libvglfaker.so not found; verify virtualgl32 installation." >&2
    exit 3
fi

if [[ ! -e "${VAAPI_DEVICE}" ]]; then
    echo "[gpu-entrypoint] WARNING: GPU render node ${VAAPI_DEVICE} not mounted; EGL hardware acceleration may fail." >&2
fi

WARBAND_BIN="${WARBAND_DIR}/mb_warband_linux"
if [[ ! -x "${WARBAND_BIN}" ]]; then
    echo "[gpu-entrypoint] ERROR: ${WARBAND_BIN} not found or not executable." >&2
    exit 1
fi

LDD_OUT="$(ldd "${WARBAND_BIN}" 2>&1 || true)"
if grep -qE "not found|wrong ELF class: ELFCLASS64" <<< "${LDD_OUT}"; then
    echo "[gpu-entrypoint] ERROR: 32-bit ldd gate failed for ${WARBAND_BIN}:" >&2
    echo "${LDD_OUT}" >&2
    exit 2
fi

if [[ "${CHECK_ONLY}" == "--check-only" ]]; then
    echo "[gpu-entrypoint] OK: 32-bit VirtualGL EGL & ldd gate passed."
    exit 0
fi

export DISPLAY=":${DISPLAY_NUM}"
Xvfb "${DISPLAY}" -screen 0 1280x720x24 -nolisten tcp &
XVFB_PID=$!
FFMPEG_PID=""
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
    if [[ -n "${FFMPEG_PID}" ]] && kill -0 "${FFMPEG_PID}" 2>/dev/null; then
        kill -INT "${FFMPEG_PID}" 2>/dev/null || true
        wait "${FFMPEG_PID}" 2>/dev/null || true
    fi
    if [[ -n "${XVFB_PID}" ]]; then
        kill -TERM "${XVFB_PID}" 2>/dev/null || true
        wait "${XVFB_PID}" 2>/dev/null || true
    fi
}

trap forward_sig INT TERM
trap cleanup EXIT

sleep 1

if [[ "${AUTOQA_RECORD_VIDEO}" == "1" ]]; then
    if [[ -e "${VAAPI_DEVICE}" ]]; then
        ffmpeg -y -f x11grab -framerate 30 -video_size 1280x720 -i "${DISPLAY}.0" \
            -vaapi_device "${VAAPI_DEVICE}" -vf "format=nv12,hwupload" -c:v h264_vaapi \
            -movflags +frag_keyframe+empty_moov \
            "${RECORD_OUT}" >/dev/null 2>&1 &
    else
        ffmpeg -y -f x11grab -framerate 30 -video_size 1280x720 -i "${DISPLAY}.0" \
            -c:v libx264 -preset ultrafast \
            -movflags +frag_keyframe+empty_moov \
            "${RECORD_OUT}" >/dev/null 2>&1 &
    fi
    FFMPEG_PID=$!
fi

cd "${WARBAND_DIR}"
if [[ "${AUTOQA_SUPERVISE}" == "1" ]]; then
    export AUTOQA_USE_VGL=1
    python3 -m autoqa.runner &
else
    vglrun -d "${VGL_DISPLAY}" ./mb_warband_linux &
fi
APP_PID=$!

set +e
wait "${APP_PID}"
RC=$?
set -e
exit "${RC}"
