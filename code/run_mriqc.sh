#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: bash run_mriqc.sh [--sublist FILE] [--jobs N] [--dry-run]
       bash run_mriqc.sh --status [--batch ID]
       bash run_mriqc.sh --set-jobs N [--batch ID]

The initial limit defaults to 8 visits. Live changes apply to future launches
in the selected batch. Active visits always finish. Use --status to list IDs.
USAGE
}

scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
# shellcheck source=code/pipeline_common.sh
source "${scriptdir}/pipeline_common.sh"
rf1_load_config

case "${1:-}" in
  --status|--set-jobs|--batch)
    exec python3 -B "$SCRIPT_DIR/mriqc_batch.py" "$@"
    ;;
esac

sublist="$BATCH_SUBLIST"
max_jobs=8
dry_run=0

while (($#)); do
  case "$1" in
    --sublist)
      sublist="$2"
      shift 2
      ;;
    --jobs)
      max_jobs="$2"
      shift 2
      ;;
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

[[ "$max_jobs" =~ ^[1-9][0-9]*$ ]] || { echo "--jobs must be positive" >&2; exit 2; }
rf1_require_file "$sublist"
rf1_require_file "${SCRIPT_DIR}/mriqc.sh"
echo "Using subject list: $sublist"
echo "MRIQC job plan: up to ${max_jobs} subject/session job(s)"

args=(--jobs "$max_jobs")
((dry_run)) && args+=(--dry-run)
rf1_read_subjects "$sublist" | python3 -u -B "$SCRIPT_DIR/mriqc_batch.py" "${args[@]}"
