#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: bash mriqc_group.sh [--dry-run]
USAGE
}

scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
# shellcheck source=code/pipeline_common.sh
source "${scriptdir}/pipeline_common.sh"
rf1_load_config

dry_run=0
while (($#)); do
  case "$1" in
    --dry-run)
      dry_run=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage
      exit 2
      ;;
  esac
done

export MRIQC_IMAGE SCRATCH_ROOT TEMPLATEFLOW_HOME MRIQC_NPROCS MRIQC_OMP_NTHREADS MRIQC_MEM_GB
RF1_USER="$(whoami)"
export RF1_USER
opts=()
if ((dry_run)); then opts+=(--dry-run); fi
exec python3 "$scriptdir/mriqc26.py" group "${opts[@]}"
