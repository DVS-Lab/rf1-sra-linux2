#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: bash run_warpkit.sh [--sublist FILE] [--session 01|02] [--jobs N] [--dry-run] [--overwrite]
USAGE
}

scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
# shellcheck source=code/pipeline_common.sh
source "${scriptdir}/pipeline_common.sh"
rf1_load_config

sublist="$BATCH_SUBLIST"
sessions=(01 02)
max_jobs=8
dry_run=0
overwrite=0
omp_threads="${OMP_THREADS:-4}"
julia_threads="${JULIA_NUM_THREADS:-1}"
julia_gc_threads="${JULIA_NUM_GC_THREADS:-1}"
warpkit_n_cpus="${WARPKIT_N_CPUS:-1}"
warpkit_backend="${WARPKIT_BACKEND:-native}"
warpkit_cmd_name="${WARPKIT_CMD:-wk-medic}"

while (($#)); do
  case "$1" in
    --session)
      [[ "${2:-}" =~ ^0[12]$ ]] || { usage; exit 2; }
      sessions=("$2")
      shift 2
      ;;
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
    --overwrite)
      overwrite=1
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

rf1_require_file "$sublist"
rf1_require_file "${SCRIPT_DIR}/warpkit.sh"
echo "Using subject list: $sublist"
echo "Warpkit job plan: up to ${max_jobs} subject/session/task/run job(s); backend ${warpkit_backend}; command ${warpkit_cmd_name}; WarpKit n_cpus ${warpkit_n_cpus}; OMP threads per job ${omp_threads}; Julia threads ${julia_threads}; Julia GC threads ${julia_gc_threads}"

worker=(bash "${SCRIPT_DIR}/warpkit.sh")
((dry_run)) && worker+=(--dry-run)
((overwrite)) && worker+=(--overwrite)

pids=()
for reuse_pass in normal reuse; do
  echo "Starting WarpKit ${reuse_pass} pass."
  while IFS= read -r sub; do
    for ses in "${sessions[@]}"; do
      if [[ "$ses" == "01" ]]; then
        tasks=(ugr trust sharedreward doors socialdoors)
      else
        tasks=(ugr doors socialdoors)
      fi
      for task in "${tasks[@]}"; do
        runs=(1 2)
        [[ "$task" == "doors" || "$task" == "socialdoors" ]] && runs=(1)
        for run in "${runs[@]}"; do
          if ((${#sessions[@]} == 1)); then
            func="$PROJECT_ROOT/bids/sub-$sub/ses-$ses/func"
            stem="sub-${sub}_ses-${ses}_task-${task}_run-${run}"
            # A short visit may have no second UGR acquisition at all.
            if ! compgen -G "$func/${stem}_*_bold.nii.gz" >/dev/null; then
              continue
            fi
          fi
          is_reuse=0
          if rf1_warpkit_reuse_spec "$sub" "$ses" "$task" "$run" >/dev/null; then
            is_reuse=1
          fi
          if [[ "$reuse_pass" == "normal" && "$is_reuse" -eq 1 ]] || \
             [[ "$reuse_pass" == "reuse" && "$is_reuse" -eq 0 ]]; then
            continue
          fi

          rf1_wait_for_jobs "$max_jobs"
          echo "Launching warpkit sub-${sub} ses-${ses} task-${task} run-${run}"
          APPTAINERENV_OMP_NUM_THREADS="$omp_threads" \
          APPTAINERENV_OPENBLAS_NUM_THREADS=1 \
          APPTAINERENV_NUMEXPR_NUM_THREADS=1 \
          APPTAINERENV_MKL_NUM_THREADS=1 \
          APPTAINERENV_JULIA_NUM_THREADS="$julia_threads" \
          APPTAINERENV_JULIA_NUM_GC_THREADS="$julia_gc_threads" \
          WARPKIT_BACKEND="$warpkit_backend" \
          WARPKIT_CMD="$warpkit_cmd_name" \
          WARPKIT_N_CPUS="$warpkit_n_cpus" \
            "${worker[@]}" "$sub" "$ses" "$task" "$run" &
          pids+=("$!")
        done
      done
    done
  done < <(rf1_read_subjects "$sublist")

  if ((${#pids[@]})); then
    rf1_wait_all "${pids[@]}"
  fi
  pids=()
done
