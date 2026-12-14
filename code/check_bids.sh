#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: bash check_bids.sh [--sublist FILE]
USAGE
}

scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
# shellcheck source=code/pipeline_common.sh
source "${scriptdir}/pipeline_common.sh"
rf1_load_config

sublist="$BATCH_SUBLIST"
while (($#)); do
  case "$1" in
    --sublist)
      sublist="$2"
      shift 2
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

rf1_require_file "$sublist"
bidsroot="${PROJECT_ROOT}/bids"
failed=0
checked=0

if [[ ! -f "${bidsroot}/dataset_description.json" ]]; then
  echo "MISSING ${bidsroot}/dataset_description.json"
  failed=1
fi

if ! python3 "${scriptdir}/participants.py" check \
  --bids-root "$bidsroot" --exclusions-root "$SOURCEDATA_EXCLUSIONS_ROOT" \
  --sublist "$sublist"
then
  failed=1
fi

source_has_dicoms() {
  local folder_sub="$1"
  local subdir
  if [[ "$folder_sub" == "11891" ]]; then
    subdir="${SOURCEDATA_ROOT}/11891/Smith-SRA-11891/Smith-SRA-11891"
  elif [[ "$folder_sub" == "12018" ]]; then
    subdir="${SOURCEDATA_ROOT}/Smith-SRA-12018/Smith-SRA-"
  elif [[ "$folder_sub" == "11128-2" ]]; then
    subdir="$(python3 "${scriptdir}/source_layout.py" primary "$SOURCEDATA_ROOT" 11128 02)" || exit 1
  else
    subdir="${SOURCEDATA_ROOT}/Smith-SRA-${folder_sub}/Smith-SRA-${folder_sub}"
  fi
  [[ -d "$subdir" ]] || return 1
  find "${subdir}/scans" -type f -name '*.dcm' -print -quit 2>/dev/null | grep -q .
}

while IFS= read -r sub; do
  subject_dir="${bidsroot}/sub-${sub}"
  if ! find "$subject_dir" -type f -name '*_T1w.nii.gz' -print -quit 2>/dev/null | grep -q .; then
    echo "MISSING ${subject_dir}/ses-*/anat/*_T1w.nii.gz (required by fMRIPrep/FreeSurfer)"
    failed=1
  fi
  for ses in 01 02; do
    folder_sub="$sub"
    [[ "$ses" == "02" ]] && folder_sub="${sub}-2"
    if ! source_has_dicoms "$folder_sub"; then
      if [[ "$ses" == "02" ]]; then
        echo "SKIP sub-${sub} ses-${ses}: no optional source DICOMs found"
        continue
      fi
      echo "MISSING source DICOMs for required sub-${sub} ses-${ses}"
      failed=1
      continue
    fi

    checked=$((checked + 1))
    session_dir="${bidsroot}/sub-${sub}/ses-${ses}"
    scans_tsv="${session_dir}/sub-${sub}_ses-${ses}_scans.tsv"
    if [[ ! -d "$session_dir" ]]; then
      echo "MISSING $session_dir"
      failed=1
      continue
    fi
    if [[ ! -f "$scans_tsv" ]]; then
      echo "MISSING $scans_tsv"
      failed=1
    elif grep -Eq $'\t20[0-9][0-9]-' "$scans_tsv"; then
      echo "UNSHIFTED $scans_tsv still contains modern acquisition dates"
      failed=1
    fi
    if ! find "${session_dir}/func" -maxdepth 1 -type f -name "*_bold.nii.gz" -print -quit 2>/dev/null | grep -q .; then
      echo "MISSING ${session_dir}/func/*_bold.nii.gz"
      failed=1
    fi
    if ! supplemental_requirements="$(python3 "${scriptdir}/source_layout.py" requirements \
      --manifest "$SUPPLEMENTAL_SOURCES_FILE" \
      --subject "$sub" \
      --session "$ses")"
    then
      failed=1
      continue
    fi
    if [[ -n "$supplemental_requirements" ]]; then
      while IFS=$'\t' read -r required_task required_run; do
        if ! rf1_check_multiecho_run \
          "$session_dir" "$sub" "$ses" "$required_task" "$required_run"
        then
          failed=1
        fi
      done <<< "$supplemental_requirements"
    fi
  done
done < <(rf1_read_subjects "$sublist")

review_report="${PROJECT_ROOT}/logs/reviews/check-bids-$(date +%Y%m%d-%H%M%S).tsv"
mkdir -p "$(dirname "$review_report")"
if ! python3 "${scriptdir}/check_events.py" \
  --sublist "$sublist" \
  --behavior-root "$BEHAVIOR_ROOT" \
  --curation-file "$BEHAVIOR_CURATION_FILE" \
  --bids-root "$bidsroot" \
  --review-tsv "$review_report" \
  --quiet-ok
then
  failed=1
fi

if ((failed)); then
  echo "CHECK FAILED: BIDS/prepdata outputs incomplete for one or more of ${checked} expected session(s)."
else
  echo "CHECK PASSED: BIDS/prepdata outputs complete for ${checked} expected session(s)."
fi
exit "$failed"
