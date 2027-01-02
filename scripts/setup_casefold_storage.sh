#!/usr/bin/env bash
# Stage 2 Case-Insensitive Storage Setup for Native Linux Warband AutoQA.
# Strictly avoids Linux kernel ext4 casefold + overlayfs/Docker overlay2 incompatibility
# by using either:
#   1) OpenZFS case-insensitive dataset + per-worker instant clones (--mode zfs)
#   2) Standalone ext4 -O casefold loopback image bind-mounted into Modules/ (--mode ext4-loopback)
set -euo pipefail

MODE=""
DATASET=""
WORKER_ID="w01"
IMAGE_PATH=""
MOUNT_DIR=""
SIZE="8G"
MOD_SRC=""
MOD_NAME="Native"
DRY_RUN=0

usage() {
    cat <<'EOF'
Usage:
  setup_casefold_storage.sh --mode zfs --dataset <pool/warband-mods> [--worker-id w01] [--mod-src <dir>] [--mod-name <name>] [--dry-run]
  setup_casefold_storage.sh --mode ext4-loopback --image <path.img> --mount-dir <dir> [--size 8G] [--mod-src <dir>] [--mod-name <name>] [--dry-run]

Safety redline:
  Never enable ext4 casefold on /var/lib/docker (overlay2 fails with "invalid argument").
  Always bind-mount the case-insensitive host directory directly into /opt/warband/Modules/<ModName>.
EOF
}

run_cmd() {
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        echo "[dry-run] $*"
    else
        echo "[exec] $*"
        "$@"
    fi
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode) [[ $# -ge 2 ]] || { echo "ERROR: --mode requires a value." >&2; exit 2; }; MODE="$2"; shift 2 ;;
        --dataset) [[ $# -ge 2 ]] || { echo "ERROR: --dataset requires a value." >&2; exit 2; }; DATASET="$2"; shift 2 ;;
        --worker-id) [[ $# -ge 2 ]] || { echo "ERROR: --worker-id requires a value." >&2; exit 2; }; WORKER_ID="$2"; shift 2 ;;
        --image) [[ $# -ge 2 ]] || { echo "ERROR: --image requires a value." >&2; exit 2; }; IMAGE_PATH="$2"; shift 2 ;;
        --mount-dir) [[ $# -ge 2 ]] || { echo "ERROR: --mount-dir requires a value." >&2; exit 2; }; MOUNT_DIR="$2"; shift 2 ;;
        --size) [[ $# -ge 2 ]] || { echo "ERROR: --size requires a value." >&2; exit 2; }; SIZE="$2"; shift 2 ;;
        --mod-src) [[ $# -ge 2 ]] || { echo "ERROR: --mod-src requires a value." >&2; exit 2; }; MOD_SRC="$2"; shift 2 ;;
        --mod-name) [[ $# -ge 2 ]] || { echo "ERROR: --mod-name requires a value." >&2; exit 2; }; MOD_NAME="$2"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
    esac
done

if [[ -z "${MODE}" ]]; then
    echo "ERROR: --mode is required (zfs | ext4-loopback)." >&2
    usage
    exit 2
fi

if [[ -z "${MOD_NAME}" || "${MOD_NAME}" == "." || "${MOD_NAME}" == ".." || ! "${MOD_NAME}" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "ERROR: Invalid --mod-name '${MOD_NAME}': must match ^[A-Za-z0-9._-]+$ and not be '.' or '..'." >&2
    exit 2
fi

if [[ "${MODE}" == "zfs" ]]; then
    if [[ -z "${DATASET}" ]]; then
        echo "ERROR: --dataset is required for --mode zfs." >&2
        exit 2
    fi
    BASE_SNAP="${DATASET}@base"
    CLONE_DS="${DATASET}-${WORKER_ID}"
    run_cmd zfs create -o casesensitivity=insensitive -o normalization=formD "${DATASET}"
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        MOUNTPOINT="/${DATASET}"
    else
        MOUNTPOINT="$(zfs get -H -o value mountpoint "${DATASET}")"
    fi
    if [[ -n "${MOD_SRC}" ]]; then
        run_cmd rsync -a --exclude=".git" "${MOD_SRC%/}/" "${MOUNTPOINT%/}/"
    fi
    run_cmd zfs snapshot "${BASE_SNAP}"
    run_cmd zfs clone "${BASE_SNAP}" "${CLONE_DS}"
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        CLONE_MOUNTPOINT="/${CLONE_DS}"
    else
        CLONE_MOUNTPOINT="$(zfs get -H -o value mountpoint "${CLONE_DS}")"
    fi
    echo "[ok] ZFS worker volume ready. Docker bind mount:"
    echo "  -v ${CLONE_MOUNTPOINT}:/opt/warband/Modules/${MOD_NAME}:rw"
    exit 0
fi

if [[ "${MODE}" == "ext4-loopback" ]]; then
    if [[ -z "${IMAGE_PATH}" || -z "${MOUNT_DIR}" ]]; then
        echo "ERROR: --image and --mount-dir are required for --mode ext4-loopback." >&2
        exit 2
    fi
    # Hard redline: never touch /var/lib/docker with ext4 casefold (resolve traversal first)
    NORM_IMAGE_PATH="$(realpath -m "${IMAGE_PATH}")"
    NORM_MOUNT_DIR="$(realpath -m "${MOUNT_DIR}")"
    if [[ "${NORM_IMAGE_PATH}" == "/var/lib/docker" || "${NORM_IMAGE_PATH}" == /var/lib/docker/* || "${NORM_MOUNT_DIR}" == "/var/lib/docker" || "${NORM_MOUNT_DIR}" == /var/lib/docker/* ]]; then
        echo "ERROR: Refusing to create or mount ext4 casefold inside /var/lib/docker (overlay2 kernel conflict)." >&2
        exit 3
    fi
    IMAGE_PATH="${NORM_IMAGE_PATH}"
    MOUNT_DIR="${NORM_MOUNT_DIR}"

    if mountpoint -q "${MOUNT_DIR}"; then
        echo "ERROR: Mount point '${MOUNT_DIR}' is already mounted; refusing to truncate/format." >&2
        exit 1
    fi

    MOD_TARGET="${MOUNT_DIR%/}/${MOD_NAME}"
    run_cmd mkdir -p "$(dirname "${IMAGE_PATH}")" "${MOUNT_DIR}"
    run_cmd truncate -s "${SIZE}" "${IMAGE_PATH}"
    run_cmd mkfs.ext4 -F -O casefold -E encoding=utf8 "${IMAGE_PATH}"
    run_cmd mount -o loop "${IMAGE_PATH}" "${MOUNT_DIR}"
    # chattr +F MUST be applied on an empty directory before copying mod files
    run_cmd mkdir -p "${MOD_TARGET}"
    run_cmd chattr +F "${MOD_TARGET}"
    if [[ -n "${MOD_SRC}" ]]; then
        run_cmd rsync -a --exclude=".git" "${MOD_SRC%/}/" "${MOD_TARGET}/"
    fi
    echo "[ok] ext4 casefold loopback volume ready (bypasses overlay2). Docker bind mount:"
    echo "  -v ${MOD_TARGET}:/opt/warband/Modules/${MOD_NAME}:rw"
    exit 0
fi

echo "ERROR: Unsupported --mode '${MODE}'. Expected zfs or ext4-loopback." >&2
exit 2
