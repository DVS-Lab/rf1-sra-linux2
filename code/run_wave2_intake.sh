#!/usr/bin/env bash
# Refresh source discovery and stage only the requested, new Wave 2 visits.
set -euo pipefail
umask 0000
scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$scriptdir/pipeline_common.sh"
rf1_load_config
cd "$PROJECT_ROOT"

apply=0
queue=0
if [[ "${1:-}" == --apply ]]; then
  apply=1
  shift
fi
if [[ "${1:-}" == --queue ]]; then
  ((apply && $# == 3)) || { echo "--queue requires --apply and exactly one visit" >&2; exit 2; }
  queue=1
  shift
fi
if (($# < 2)) || [[ ! "$1" =~ ^work/[A-Za-z0-9][A-Za-z0-9_-]*$ ]]; then
  echo "Usage: bash code/run_wave2_intake.sh [--apply [--queue]] work/NEW_DIRECTORY SUBJECT:UGR_RUNS [...]" >&2
  exit 2
fi
out="$1"
shift
seen=" "
for spec in "$@"; do
  if [[ ! "$spec" =~ ^[0-9]{5}:[12]$ ]]; then
    echo "Expected a five-digit ID followed by :1 or :2" >&2
    exit 2
  fi
  sub="${spec%:*}"
  [[ "$seen" != *" $sub "* ]] || { echo "Duplicate subject $sub" >&2; exit 2; }
  seen+="$sub "
done

mkdir -p work
exec 8>>work/.wave2-stage.lock
flock -n 8 || { echo "Another Wave 2 intake is staging." >&2; exit 1; }
exec 9>>work/.wave2-intake.lock
if ((!queue)); then
  flock -n 9 || { echo "Another Wave 2 intake or processing job is active." >&2; exit 1; }
fi
python3 code/plan_source_intake.py --private-dir "$out" \
  --source-root "$SOURCEDATA_ROOT" --exclusions-root "$SOURCEDATA_EXCLUSIONS_ROOT" \
  --manifest "$SUPPLEMENTAL_SOURCES_FILE"

held=0
passed=0
for spec in "$@"; do
  sub="${spec%:*}"
  status="$(awk -F '\t' -v id="$sub" '$1 == id && $2 == "02" {print $3}' "$out/sessions.tsv")"
  case "$status" in
    existing_bids_not_revalidated)
      echo "SKIP $sub ses-02: already present, not revalidated"
      continue ;;
    new_session_candidate) ;;
    *)
      echo "HOLD $sub ses-02: ${status:-not found in eligible inventory}"
      held=$((held + 1))
      continue ;;
  esac

  # Run separately so a failed conversion cannot block another new visit.
  args=(--wave2-ugr-runs "${spec#*:}" "$sub" 02)
  log="$out/$sub.log"
  echo "PREVIEW $sub ses-02; details: $log"
  if ! bash code/prepdata.sh --dry-run "${args[@]}" >"$log" 2>&1 ||
     ! grep -q '^Dry run: not converting' "$log"; then
    echo "HOLD $sub ses-02: preview did not reach conversion"
    grep '^STOP: 11128 ' "$log" || true
  elif ((!apply)); then
    echo "PREVIEW PASSED $sub ses-02; no conversion requested"
    continue
  elif ! RF1_QUEUE_INSTALL="$queue" bash code/prepdata.sh "${args[@]}" >>"$log" 2>&1; then
    echo "HOLD $sub ses-02: prepdata failed; inspect $log before retrying"
    if [[ "$sub" == 11203 ]]; then
      grep -E '^(STOP: 11203 |11203 (SOURCE|BEHAVIOR|MAPPING) PASSED:|Relative (starts|triggers) |Timing matches within |Candidate series: |Incomplete evidence; |[0-9]+ \| (ugr|socialdoors|doors) \| )' "$log" || true
    fi
    grep -E '^ACQUISITION |^STOP: (11128|BOLD mismatch:|Review staged task-series|Staged acquisition inventory|Missing or empty:)|^REVIEW REQUIRED sub-[0-9]+_ses-02_.*: source_missing$' "$log" || true
  elif [[ ! -d "bids/sub-$sub/ses-02" ]]; then
    echo "HOLD $sub ses-02: no installed session"
  else
    grep -E '^ACQUISITION |^11128 (TIMING|MAPPING) PASSED:|^11203 (SOURCE|BEHAVIOR|MAPPING) PASSED:|^Relative (starts|triggers) |^Timing matches within |^Candidate series: |^Wave 2 (waiting|install lock)' "$log" | sort -u || true
    printf '%s\n' "$sub" > "$out/$sub.txt"
    if bash code/check_bids.sh --sublist "$out/$sub.txt" >>"$log" 2>&1; then
      printf '%s\n' "$sub" >> "$out/bids-passed.txt"
      echo "PASS $sub ses-02: installed and BIDS checked ($((2 + ${spec#*:})) runs)"
      passed=$((passed + 1))
      continue
    fi
    echo "HOLD $sub ses-02: installed but post-check failed; do not reconvert"
  fi
  held=$((held + 1))
done
echo "New BIDS visits verified: $passed; held: $held. No downstream jobs launched."
if ((passed)); then
  echo "Validated new visits: $out/bids-passed.txt"
fi
((held == 0))
