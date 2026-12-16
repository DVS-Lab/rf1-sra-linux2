#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: bash mriqc.sh [--dry-run] [--legacy] SUBJECT SESSION
USAGE
}

scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
# shellcheck source=code/pipeline_common.sh
source "${scriptdir}/pipeline_common.sh"
rf1_load_config

legacy=0
dry_run=0
while (($#)); do
  case "$1" in
    --legacy)
      legacy=1
      shift
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      usage
      exit 2
      ;;
    *)
      break
      ;;
  esac
done

if (($# != 2)); then
  usage
  exit 2
fi

sub="$1"
ses="$2"
# Isolated repair projects carry a frozen 24.0.2 output contract.
if [[ -f "${PROJECT_ROOT}/repair.json" ]]; then legacy=1; fi
if ((!legacy)); then
  export MRIQC_IMAGE SCRATCH_ROOT TEMPLATEFLOW_HOME MRIQC_NPROCS MRIQC_OMP_NTHREADS MRIQC_MEM_GB
  RF1_USER="$(whoami)"
  export RF1_USER
  opts=()
  if ((dry_run)); then opts+=(--dry-run); fi
  if [[ -d "${SOURCEDATA_EXCLUSIONS_ROOT}/Smith-SRA-${sub}" ]]; then
    echo "Source exclusion, skipping subject."
    exit 0
  fi
  exec python3 "$scriptdir/mriqc26.py" participant "$sub" "$ses" "${opts[@]}"
fi

# Historical, isolated repair workflows are pinned to their original release.
MRIQC_IMAGE="${TOOLS_ROOT}/mriqc-24.0.2.simg"
bidsdir="${PROJECT_ROOT}/bids"
outdir="${PROJECT_ROOT}/derivatives/mriqc"
scratch="${SCRATCH_ROOT}/$(whoami)/mriqc-sub-${sub}-ses-${ses}"
if [[ "$sub" == "10668" && -f "${PROJECT_ROOT}/bids/sub-10668/ses-01/.rf1-10668-repair.json" ]]; then
  scratch="${scratch}-sharedreward-repair-v1"
fi

if [[ ! -d "${bidsdir}/sub-${sub}/ses-${ses}" ]]; then
  echo "No BIDS data for optional sub-${sub} ses-${ses}; skipping MRIQC."
  exit 0
fi

export APPTAINERENV_TEMPLATEFLOW_HOME=/opt/templateflow

cmd=(
  apptainer run --cleanenv
  -B "${TEMPLATEFLOW_HOME}:/opt/templateflow"
  -B "${bidsdir}:/data"
  -B "${outdir}:/out"
  -B "${scratch}:/scratch"
  "$MRIQC_IMAGE"
  /data /out participant
  --participant_label "$sub"
  --session-id "$ses"
  --modalities bold
  --no-sub
  --nprocs "$MRIQC_NPROCS"
  --omp-nthreads "$MRIQC_OMP_NTHREADS"
  --mem-gb "$MRIQC_MEM_GB"
  -w /scratch
)

printf 'MRIQC scratch: %s\n' "$scratch"
printf 'MRIQC resources: nprocs=%s, omp-nthreads=%s, mem-gb=%s\n' \
  "$MRIQC_NPROCS" "$MRIQC_OMP_NTHREADS" "$MRIQC_MEM_GB"
printf 'MRIQC command:'
printf ' %q' "${cmd[@]}"
printf '\n'
if ((dry_run)); then
  echo "Dry run: not launching MRIQC."
  exit 0
fi

mkdir -p "$outdir" "$scratch"
rf1_require_file "$MRIQC_IMAGE"
"${cmd[@]}"
