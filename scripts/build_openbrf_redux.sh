#!/usr/bin/env bash
# Build 64-bit native Linux OpenBRF Redux image or extract binary for Stage 1 static audit.
# Usage:
#   ./scripts/build_openbrf_redux.sh [--image-tag warband-openbrf:latest] [--extract-to /usr/local/bin/openbrf]
set -euo pipefail

IMAGE_TAG="warband-openbrf:latest"
EXTRACT_TO=""
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --image-tag)
      IMAGE_TAG="$2"
      shift 2
      ;;
    --extract-to)
      EXTRACT_TO="$2"
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

docker build -f "${REPO_ROOT}/docker/openbrf-redux/Dockerfile" -t "${IMAGE_TAG}" "${REPO_ROOT}"

if [[ -n "${EXTRACT_TO}" ]]; then
  CID="$(docker create "${IMAGE_TAG}")"
  trap 'docker rm -f "${CID}" >/dev/null 2>&1 || true' EXIT
  docker cp "${CID}:/usr/local/bin/openbrf" "${EXTRACT_TO}"
  chmod +x "${EXTRACT_TO}"
  echo "[openbrf-build] Extracted native Linux openbrf binary to ${EXTRACT_TO}"
fi
