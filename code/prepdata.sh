#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: bash prepdata.sh [--dry-run] [--overwrite] [--include-source-excluded] [--wave2-ugr-runs 1|2] SUBJECT SESSION

Converts DICOMs and behavior to BIDS, defaces T1w and FLAIR, shifts scans.tsv
dates, validates the staged session, and stops. Run MRIQC separately.
USAGE
}

scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
# shellcheck source=code/pipeline_common.sh
source "${scriptdir}/pipeline_common.sh"
rf1_load_config

dry_run=0
overwrite=0
include_source_excluded=0
wave2_ugr_runs=""
while (($#)); do
  case "$1" in
    --wave2-ugr-runs)
      [[ "${2:-}" =~ ^[12]$ ]] || { usage; exit 2; }
      wave2_ugr_runs="$2"
      shift 2
      ;;
    --dry-run)
      dry_run=1
      shift
      ;;
    --overwrite)
      overwrite=1
      shift
      ;;
    --include-source-excluded)
      include_source_excluded=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --)
      shift
      break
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
if [[ "$sub" == 11203 && "$ses" == 02 ]]; then
  # Even a direct conversion must check the interrupted UGR visit in scratch.
  wave2_ugr_runs="${wave2_ugr_runs:-2}"
fi
if [[ -n "$wave2_ugr_runs" ]] && [[ "$ses" != 02 || "$overwrite" != 0 || "$include_source_excluded" != 0 ]]; then
  echo "Wave 2 intake requires a new, non-excluded session 02." >&2
  exit 2
fi
if [[ ! "$ses" =~ ^0[12]$ ]]; then
  echo "Session must be 01 or 02, got: $ses" >&2
  exit 2
fi

rf1_require_dir "$BEHAVIOR_ROOT"
rf1_require_file "$SUPPLEMENTAL_SOURCES_FILE"
echo "Using private behavior root: $BEHAVIOR_ROOT"

excluded_source="${SOURCEDATA_EXCLUSIONS_ROOT}/Smith-SRA-${sub}"
if ((!include_source_excluded)) && [[ -d "$excluded_source" ]]; then
  echo "SKIP source-excluded sub-${sub}: $excluded_source"
  exit 0
fi

bidsroot="${PROJECT_ROOT}/bids"
scratch_user="${SCRATCH_ROOT}/$(whoami)"

cutoff="${SCANNER_UPGRADE_CUTOFF:-2025-03-04}"
cutoff_epoch="$(date -d "$cutoff" +%s)"

if [[ "$ses" == "02" ]]; then
  folder_sub="${sub}-2"
  dicom_template="/sourcedata/Smith-SRA-{subject}-2/Smith-SRA-{subject}-2/scans/*/*/DICOM/files/*.dcm"
  heuristic_name="heuristics_XA30.py"
  seen="XA30 heuristic, session 2"
else
  folder_sub="$sub"
  dicom_template="/sourcedata/Smith-SRA-{subject}/Smith-SRA-{subject}/scans/*/*/DICOM/files/*.dcm"
fi

if [[ "$ses" == "01" && "$sub" == "11891" ]]; then
  subdir="${SOURCEDATA_ROOT}/11891/Smith-SRA-11891/Smith-SRA-11891"
  dicom_template="/sourcedata/11891/Smith-SRA-{subject}/Smith-SRA-{subject}/scans/*/*/DICOM/files/*.dcm"
  echo "Using special source layout for sub-${sub} ses-${ses}: $subdir"
elif [[ "$ses" == "01" && "$sub" == "12018" ]]; then
  subdir="${SOURCEDATA_ROOT}/Smith-SRA-12018/Smith-SRA-"
  dicom_template="/sourcedata/Smith-SRA-{subject}/Smith-SRA-/scans/*/*/DICOM/files/*.dcm"
  echo "Using preserved malformed source layout for sub-${sub} ses-${ses}: $subdir"
elif [[ "$folder_sub" == "11128-2" ]]; then
  subdir="$(python3 "$scriptdir/source_layout.py" primary "$SOURCEDATA_ROOT" 11128 02)"
  rel="${subdir#"${SOURCEDATA_ROOT%/}"/}"
  placeholder='{subject}'
  dicom_template="/sourcedata/${rel//11128/$placeholder}/scans/*/*/DICOM/files/*.dcm"
  verify_11128=("${REPAIR_PYTHON:-${TOOLS_ROOT}/anaconda/tug87422/envs/tedana-26.0.3/bin/python}"
    "$scriptdir/verify_11128.py" "$SOURCEDATA_ROOT" "$BEHAVIOR_ROOT")
  "${verify_11128[@]}"
else
  subdir="${SOURCEDATA_ROOT}/Smith-SRA-${folder_sub}/Smith-SRA-${folder_sub}"
fi
scandir="${subdir}/scans"
if [[ ! -d "$subdir" ]]; then
  if [[ "$ses" == "02" ]]; then
    echo "No source directory for optional sub-${sub} ses-${ses}; skipping."
    exit 0
  fi
  echo "Required source directory not found: $subdir" >&2
  exit 1
fi

if ! find "$scandir" -type f -name '*.dcm' -print -quit 2>/dev/null | grep -q .; then
  if [[ "$ses" == "02" ]]; then
    echo "No DICOMs for optional sub-${sub} ses-${ses}; skipping."
    exit 0
  fi
  echo "No DICOMs found under required scan directory: $scandir" >&2
  exit 1
fi

if [[ "$ses" == "01" ]]; then
  epoch="$(find "$scandir" -type f -name '*.dcm' -printf '%T@ %p\n' 2>/dev/null | sort -n | tail -1 | awk '{print int($1)}' || true)"
  [[ -z "${epoch:-}" ]] && epoch="$(stat -c %Y "$subdir" 2>/dev/null || echo 0)"
  if [[ "$sub" == "11433" || "$epoch" -le "$cutoff_epoch" ]]; then
    heuristic_name="heuristics_rf1.py"
  else
    heuristic_name="heuristics_XA30.py"
  fi
  seen="$(date -d "@$epoch" '+%Y-%m-%d %H:%M:%S')"
fi

if [[ "$sub" == "11935" && "$ses" == "01" ]]; then
  heuristic_name="heuristics_11935.py"
  seen="Ryan/PI reviewed Faces 25/26, Doors 29/30"
fi
heuristic_host="${scriptdir}/${heuristic_name}"
rf1_require_file "$heuristic_host"
echo "Heuristic chosen for sub-${sub} ses-${ses}: ${heuristic_name} [seen=${seen}; cutoff=${cutoff}]"

for localizer in "$scandir"/*-localizer; do
  [[ -d "$localizer" ]] || continue
  echo "Leaving raw localizer in place: $localizer"
done

target_session="${bidsroot}/sub-${sub}/ses-${ses}"
target_heudiconv="${bidsroot}/.heudiconv/${sub}/ses-${ses}"
guard_new_visit() {
  if [[ -e "$target_session" || -L "$target_session" || -e "$target_heudiconv" || -L "$target_heudiconv" || -d "$excluded_source" ]]; then
    echo "STOP: session, conversion metadata or source exclusion already exists for sub-${sub} ses-${ses}" >&2
    exit 1
  fi
}
if [[ -n "$wave2_ugr_runs" ]]; then
  guard_new_visit
fi
if [[ "$sub" == "11935" && "$ses" == "01" && -e "$target_session" ]]; then
  echo "Refusing reconversion over 11935: use the isolated reviewed-source repair runner." >&2
  exit 1
fi
if [[ "$sub" == "10668" && "$ses" == "01" && -e "$target_session" ]]; then
  echo "Refusing reconversion over sub-10668 ses-01: use repair_10668.py for the preserved live repair." >&2
  echo "Fresh conversion is supported when no canonical session exists; archive existing data/derivatives first." >&2
  exit 1
fi
if [[ -e "$target_session" && "$overwrite" -ne 1 ]]; then
  echo "Refusing to overwrite existing BIDS session without --overwrite: $target_session" >&2
  exit 1
fi

if ((dry_run)); then
  stage_root="${scratch_user}/prepdata-sub-${sub}-ses-${ses}.DRYRUN"
else
  mkdir -p "$bidsroot" "$scratch_user"
  stage_root="$(mktemp -d "${scratch_user}/prepdata-sub-${sub}-ses-${ses}.XXXXXX")"
  cleanup() {
    rm -rf "$stage_root"
  }
  trap cleanup EXIT
fi

supplement_count="$(python3 "${scriptdir}/source_layout.py" count \
  --manifest "$SUPPLEMENTAL_SOURCES_FILE" \
  --subject "$sub" \
  --session "$ses")"
supplemental_requirements=""
if ((supplement_count > 0)); then
  layout_cmd=(
    python3 "${scriptdir}/source_layout.py" prepare
    --manifest "$SUPPLEMENTAL_SOURCES_FILE"
    --source-root "$SOURCEDATA_ROOT"
    --subject "$sub"
    --session "$ses"
  )
  ((!dry_run)) && layout_cmd+=(--output-root "$stage_root")
  dicom_template="$("${layout_cmd[@]}")"
  echo "Using ${supplement_count} reviewed supplemental DICOM source(s) for sub-${sub} ses-${ses}."
  supplemental_requirements="$(python3 "${scriptdir}/source_layout.py" requirements \
    --manifest "$SUPPLEMENTAL_SOURCES_FILE" \
    --subject "$sub" \
    --session "$ses")"
  echo "HeuDiConv grouping: custom collision-free reviewed-source grouping."
fi

cmd=(
  apptainer run --cleanenv
  -B "${PROJECT_ROOT}:/project"
  -B "${stage_root}:/out"
  -B "${SOURCEDATA_ROOT}:/sourcedata"
  "$HEUDICONV_IMAGE"
  -d "$dicom_template"
  -o /out/bids/
  -f "/project/code/${heuristic_name}"
  -s "$sub"
  -ss "$ses"
)
if ((supplement_count > 0)); then
  cmd+=(--grouping custom)
fi
cmd+=(
  -c dcm2niix
  -b --minmeta --overwrite
)

printf 'HeuDiConv command:'
printf ' %q' "${cmd[@]}"
printf '\n'
if ((dry_run)); then
  echo "Dry run: not converting, defacing, or shifting dates."
  exit 0
fi

rf1_require_file "$HEUDICONV_IMAGE"
"${cmd[@]}"

staged_session="${stage_root}/bids/sub-${sub}/ses-${ses}"
staged_heudiconv="${stage_root}/bids/.heudiconv/${sub}/ses-${ses}"
staged_dataset_description="${stage_root}/bids/dataset_description.json"
target_dataset_description="${bidsroot}/dataset_description.json"
rf1_require_dir "$staged_session"

acquisition_python="${RF1_ACQUISITION_PYTHON:-${REPAIR_PYTHON:-${TOOLS_ROOT}/anaconda/tug87422/envs/tedana-26.0.3/bin/python}}"
if [[ -n "$wave2_ugr_runs" ]]; then
  # A truncated download can still produce a valid-looking subset of the visit.
  if [[ "$sub" == 11203 ]]; then
    "$acquisition_python" "${scriptdir}/check_wave2_stage.py" "$stage_root" "$sub" "$wave2_ugr_runs" \
      --source "$SOURCEDATA_ROOT" --behavior "$BEHAVIOR_ROOT"
  else
    python3 "${scriptdir}/check_wave2_stage.py" "$stage_root" "$sub" "$wave2_ugr_runs"
  fi
fi
if [[ "$folder_sub" == "11128-2" ]]; then
  "${verify_11128[@]}" --stage "$stage_root"
fi

# The reviewed task reassignment must also survive a conversion from scratch.
if [[ "$sub" == "10668" && "$ses" == "01" ]]; then
  repair_python="${REPAIR_PYTHON:-${TOOLS_ROOT}/anaconda/tug87422/envs/tedana-26.0.3/bin/python}"
  repair_inventory="${REPAIR_10668_INVENTORY:-${PROJECT_ROOT}/work/sharedreward-source-validity-20260916-000438/inventory.json}"
  "$repair_python" "${scriptdir}/repair_10668.py" stage --apply \
    --project-root "$PROJECT_ROOT" --bids-root "${stage_root}/bids" \
    --inventory "$repair_inventory" --behavior-root "$BEHAVIOR_ROOT"
fi

# Check the actual staged images, including any reviewed task reassignment.
"$acquisition_python" "${scriptdir}/check_acquisition.py" "$staged_session"

# Validate baseline metadata before replacing any canonical session output.
# Later visits must never replace age at the baseline visit.
if [[ ! -d "$excluded_source" ]]; then
  participant_preview=(python3 "${scriptdir}/participants.py" build
    --bids-root "$bidsroot" --exclusions-root "$SOURCEDATA_EXCLUSIONS_ROOT"
    --subject "$sub")
  if [[ "$ses" == "01" ]]; then
    participant_preview+=(--seqinfo-file "${staged_heudiconv}/info/dicominfo_ses-01.tsv")
  fi
  "${participant_preview[@]}"
fi

if [[ -n "$supplemental_requirements" ]]; then
  while IFS=$'\t' read -r required_task required_run; do
    rf1_check_multiecho_run \
      "$staged_session" "$sub" "$ses" "$required_task" "$required_run"
  done <<< "$supplemental_requirements"
fi

behavior_cmd=(
  python3 "${scriptdir}/convert_behavior.py"
  --subject "$sub"
  --session "$ses"
  --behavior-root "$BEHAVIOR_ROOT"
  --curation-file "$BEHAVIOR_CURATION_FILE"
  --bids-root "${stage_root}/bids"
  --preserve-existing-from "$bidsroot"
  --overwrite
)
printf 'Behavior conversion command:'
printf ' %q' "${behavior_cmd[@]}"
printf '\n'
"${behavior_cmd[@]}"

t1_files=()
if [[ -d "${staged_session}/anat" ]]; then
  while IFS= read -r -d '' t1; do
    t1_files+=("$t1")
  done < <(find "${staged_session}/anat" -maxdepth 1 -type f \
    -name "sub-${sub}_ses-${ses}*_T1w.nii.gz" -print0 | sort -z)
fi
if ((${#t1_files[@]} > 0)); then
  if [[ "$PYDEFACE_CMD" == */* ]]; then
    if [[ ! -x "$PYDEFACE_CMD" ]]; then
      echo "Configured pydeface executable is not executable: $PYDEFACE_CMD" >&2
      exit 1
    fi
  elif ! command -v "$PYDEFACE_CMD" >/dev/null 2>&1; then
    echo "Configured pydeface command was not found on PATH: $PYDEFACE_CMD" >&2
    exit 1
  fi
  for t1 in "${t1_files[@]}"; do
    echo "Defacing staged T1w: $t1"
    "$PYDEFACE_CMD" "$t1"
    def="${t1%.nii.gz}_defaced.nii.gz"
    [[ -f "$def" ]] && mv -f "$def" "$t1"
  done
fi

# Process every FLAIR on its own grid, including visits without a T1w.
# The staged session is discarded on any error, before replacing live data.
if [[ -d "$staged_session/anat" ]]; then
  PYDEFACE_CMD="$PYDEFACE_CMD" "$acquisition_python" -B \
    "$scriptdir/deface_flair.py" --conversion "$staged_session"
fi

scans_tsv="${staged_session}/sub-${sub}_ses-${ses}_scans.tsv"
[[ -f "$scans_tsv" ]] && python3 "${scriptdir}/shiftdates.py" "$scans_tsv"

review_report="${PROJECT_ROOT}/logs/reviews/prepdata-sub-${sub}-ses-${ses}-$(date +%Y%m%d-%H%M%S).tsv"
mkdir -p "$(dirname "$review_report")"
python3 "${scriptdir}/check_events.py" \
  --subject "$sub" \
  --session "$ses" \
  --behavior-root "$BEHAVIOR_ROOT" \
  --curation-file "$BEHAVIOR_CURATION_FILE" \
  --bids-root "${stage_root}/bids" \
  --review-tsv "$review_report"

if [[ -n "$wave2_ugr_runs" ]]; then
  if [[ "${RF1_QUEUE_INSTALL:-0}" == 1 ]]; then
    # The intake parent keeps the same open file description through check_bids.
    python3 - "$PROJECT_ROOT/work/.wave2-intake.lock" <<'PY'
import fcntl, os, sys
if not os.path.samestat(os.fstat(9), os.stat(sys.argv[1])):
    sys.exit("STOP: missing shared intake lock descriptor")
print("Wave 2 waiting for exclusive install lock; staged checks passed.", flush=True)
fcntl.flock(9, fcntl.LOCK_EX)
PY
    echo "Wave 2 install lock acquired; rechecking session and exclusions."
    rf1_require_dir "$SOURCEDATA_EXCLUSIONS_ROOT"
  fi
  guard_new_visit
  rf1_require_file "$scans_tsv"
  for staged_sidecar in "${stage_root}"/bids/task-*_events.json; do
    [[ -f "$staged_sidecar" ]] || continue
    current="${bidsroot}/$(basename "$staged_sidecar")"
    if [[ -e "$current" ]] && ! cmp -s "$current" "$staged_sidecar"; then
      echo "STOP: shared events sidecar differs: $current" >&2
      exit 1
    fi
  done
fi

if [[ ! -f "$target_dataset_description" ]]; then
  if [[ -f "$staged_dataset_description" ]]; then
    cp "$staged_dataset_description" "$target_dataset_description"
  else
    printf '%s\n' \
      '{' \
      '  "Name": "RF1-SRA Linux2 fMRI",' \
      '  "BIDSVersion": "1.8.0",' \
      '  "DatasetType": "raw"' \
      '}' > "$target_dataset_description"
  fi
fi

for staged_sidecar in "${stage_root}"/bids/task-*_events.json; do
  [[ -f "$staged_sidecar" ]] || continue
  [[ -n "$wave2_ugr_runs" && -e "${bidsroot}/$(basename "$staged_sidecar")" ]] && continue
  cp "$staged_sidecar" "${bidsroot}/$(basename "$staged_sidecar")"
done

if [[ -e "$target_session" ]]; then
  ((overwrite)) || { echo "STOP: session appeared during staging" >&2; exit 1; }
  echo "Removing existing BIDS session immediately before installing staged output: $target_session"
  rf1_remove_tree_under "$bidsroot" "$target_session"
fi
mkdir -p "$(dirname "$target_session")"
mv "$staged_session" "$target_session"

if [[ -d "$staged_heudiconv" ]]; then
  if [[ -e "$target_heudiconv" ]]; then
    [[ -z "$wave2_ugr_runs" ]] || { echo "STOP: conversion metadata appeared during staging" >&2; exit 1; }
    echo "Removing existing HeuDiConv metadata immediately before installing staged metadata: $target_heudiconv"
    rf1_remove_tree_under "${bidsroot}/.heudiconv" "$target_heudiconv"
  fi
  mkdir -p "$(dirname "$target_heudiconv")"
  mv "$staged_heudiconv" "$target_heudiconv"
fi

if [[ ! -d "$excluded_source" ]]; then
  python3 "${scriptdir}/participants.py" build --apply \
    --bids-root "$bidsroot" --exclusions-root "$SOURCEDATA_EXCLUSIONS_ROOT" \
    --subject "$sub"
  python3 "${scriptdir}/participants.py" check \
    --bids-root "$bidsroot" --exclusions-root "$SOURCEDATA_EXCLUSIONS_ROOT" \
    --subject "$sub"
fi
