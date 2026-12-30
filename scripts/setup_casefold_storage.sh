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
        --mode) MODE="$2"; shift 2 ;;
        --dataset) DATASET="$2"; shift 2 ;;
        --worker-id) WORKER_ID="$2"; shift 2 ;;
        --image) IMAGE_PATH="$2"; shift 2 ;;
        --mount-dir) MOUNT_DIR="$2"; shift 2 ;;
        --size) SIZE="$2"; shift 2 ;;
        --mod-src) MOD_SRC="$2"; shift 2 ;;
        --mod-name) MOD_NAME="$2"; shift 2 ;;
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

if [[ "${MODE}" == "zfs" ]]; then
    if [[ -z "${DATASET}" ]]; then
        echo "ERROR: --dataset is required for --mode zfs." >&2
        exit 2
    fi
    BASE_SNAP="${DATASET}@base"
    CLONE_DS="${DATASET}-${WORKER_ID}"
    run_cmd zfs create -o casesensitivity=insensitive -o normalization=formD "${DATASET}"
    if [[ -n "${MOD_SRC}" ]]; then
        run_cmd rsync -a "${MOD_SRC%/}/" "/${DATASET}/"
    fi
    run_cmd zfs snapshot "${BASE_SNAP}"
    run_cmd zfs clone "${BASE_SNAP}" "${CLONE_DS}"
    echo "[ok] ZFS worker volume ready. Docker bind mount:"
    echo "  -v /${CLONE_DS}:/opt/warband/Modules/${MOD_NAME}:rw"
    exit 0
fi

if [[ "${MODE}" == "ext4-loopback" ]]; then
    if [[ -z "${IMAGE_PATH}" || -z "${MOUNT_DIR}" ]]; then
        echo "ERROR: --image and --mount-dir are required for --mode ext4-loopback." >&2
        exit 2
    fi
    # Hard redline: never touch /var/lib/docker with ext4 casefold
    if [[ "${IMAGE_PATH}" == /var/lib/docker* || "${MOUNT_DIR}" == /var/lib/docker* ]]; then
        echo "ERROR: Refusing to create or mount ext4 casefold inside /var/lib/docker (overlay2 kernel conflict)." >&2
        exit 3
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
        run_cmd rsync -a "${MOD_SRC%/}/" "${MOD_TARGET}/"
    fi
    echo "[ok] ext4 casefold loopback volume ready (bypasses overlay2). Docker bind mount:"
    echo "  -v ${MOD_TARGET}:/opt/warband/Modules/${MOD_NAME}:rw"
    exit 0
fi

echo "ERROR: Unsupported --mode '${MODE}'. Expected zfs or ext4-loopback." >&2
exit 2
