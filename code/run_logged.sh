#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage: bash run_logged.sh [--label LABEL] [--include-full-log] [--publish] -- COMMAND [ARGS...] [--check CHECK_COMMAND [ARGS...]]

Runs COMMAND, writes one timestamped raw log under ignored logs/runs/, and
writes one compact Git-trackable record under logs/records/.

The -- marker means run_logged.sh options stop there and the real command
starts after it. The optional --check marker starts a checker command that runs
only after COMMAND exits 0. A final --check without a checker command is
passed through as an argument to COMMAND.
--publish uploads just this record to origin/main, including failed runs.
Use only for commands whose arguments and recorded output are shareable.
USAGE
}

scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
# shellcheck source=code/pipeline_common.sh
source "${scriptdir}/pipeline_common.sh"
rf1_load_config

label=""
include_full_log=0
publish=0
while (($#)); do
  case "$1" in
    --label)
      label="$2"
      shift 2
      ;;
    --include-full-log)
      include_full_log=1
      shift
      ;;
    --publish)
      publish=1
      shift
      ;;
    --)
      shift
      break
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

if (($# == 0)); then
  usage
  exit 2
fi

cmd=()
check_cmd=()
while (($#)); do
  if [[ "$1" == "--check" && $# -gt 1 ]]; then
    shift
    check_cmd=("$@")
    break
  fi
  cmd+=("$1")
  shift
done

if ((${#cmd[@]} == 0)); then
  usage
  exit 2
fi

if [[ -z "$label" ]]; then
  label="$(basename "${cmd[0]}")"
  label="${label%.*}"
fi
label="$(printf '%s' "$label" | tr -c 'A-Za-z0-9_.-' '_')"
timestamp="$(date +%Y%m%d-%H%M%S)"
raw_dir="${PROJECT_ROOT}/logs/runs"
record_dir="${PROJECT_ROOT}/logs/records"
raw_log="${raw_dir}/${timestamp}_${label}.log"
record="${record_dir}/${timestamp}_${label}.md"
status_file="${raw_log}.status"
mkdir -p "$raw_dir" "$record_dir"

git_commit="$(git -C "$PROJECT_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
branch="$(git -C "$PROJECT_ROOT" branch --show-current 2>/dev/null || echo unknown)"
host="$(hostname 2>/dev/null || echo unknown)"
user="$(whoami 2>/dev/null || echo unknown)"
cwd="$(pwd)"

command_string="$(printf '%q ' "${cmd[@]}")"
command_string="${command_string% }"
check_string=""
if ((${#check_cmd[@]})); then
  check_string="$(printf '%q ' "${check_cmd[@]}")"
  check_string="${check_string% }"
fi

echo "Writing raw log: $raw_log"
echo "Writing run record: $record"

set +e
(
  command_status=0
  check_status=none
  final_status=0

  echo "RUN START: ${timestamp}"
  echo "PROJECT_ROOT: ${PROJECT_ROOT}"
  echo "GIT: ${branch} ${git_commit}"
  echo "HOST: ${host}"
  echo "USER: ${user}"
  echo "PWD: ${cwd}"
  echo "COMMAND: ${command_string}"
  echo

  "${cmd[@]}"
  command_status=$?
  echo
  echo "COMMAND EXIT: ${command_status}"

  if ((${#check_cmd[@]})) && ((command_status == 0)); then
    echo
    echo "CHECK COMMAND: ${check_string}"
    echo
    "${check_cmd[@]}"
    check_status=$?
    echo
    echo "CHECK EXIT: ${check_status}"
  elif ((${#check_cmd[@]})); then
    check_status="skipped"
    echo
    echo "CHECK SKIPPED: command failed, so post-run outputs were not validated."
  fi

  final_status="$command_status"
  if [[ "$check_status" =~ ^[0-9]+$ ]] && ((check_status != 0)); then
    final_status="$check_status"
  fi
  {
    printf 'COMMAND_STATUS=%s\n' "$command_status"
    printf 'CHECK_STATUS=%s\n' "$check_status"
  } > "$status_file"
  exit "$final_status"
) 2>&1 | tee "$raw_log"
run_status=${PIPESTATUS[0]}
set -e

COMMAND_STATUS="unknown"
CHECK_STATUS="none"
if [[ -f "$status_file" ]]; then
  # shellcheck disable=SC1090
  source "$status_file"
  rm -f "$status_file"
fi

summary="$(grep -E 'CHECK (PASSED|FAILED):' "$raw_log" | tail -n 1 || true)"
[[ -n "$summary" ]] || summary="$(grep -E 'CHECK SKIPPED:' "$raw_log" | tail -n 1 || true)"
if [[ -z "$summary" ]]; then
  if [[ "$CHECK_STATUS" == "skipped" ]]; then
    summary="CHECK SKIPPED: command failed, so post-run outputs were not validated."
  elif [[ "$COMMAND_STATUS" != "0" ]]; then
    if [[ "$CHECK_STATUS" == "none" ]]; then
      summary="COMMAND FAILED: exit ${COMMAND_STATUS}; no check command was provided."
    else
      summary="COMMAND FAILED: exit ${COMMAND_STATUS}; check status ${CHECK_STATUS}."
    fi
  elif [[ "$CHECK_STATUS" == "none" ]]; then
    summary="COMMAND COMPLETED: no check command provided."
  elif [[ "$CHECK_STATUS" == "0" ]]; then
    summary="CHECK COMPLETED: exit 0; no CHECK PASSED/FAILED line found."
  else
    summary="CHECK FAILED: exit ${CHECK_STATUS}; no CHECK PASSED/FAILED line found."
  fi
fi
include_tail=0
if [[ "$COMMAND_STATUS" != "0" ]]; then
  include_tail=1
elif [[ "$CHECK_STATUS" != "none" && "$CHECK_STATUS" != "skipped" && "$CHECK_STATUS" != "0" ]]; then
  include_tail=1
fi

{
  echo "# Run Record: ${label}"
  echo
  echo "- Timestamp: ${timestamp}"
  echo "- Branch: ${branch}"
  echo "- Commit: ${git_commit}"
  echo "- Host: ${host}"
  echo "- User: ${user}"
  echo "- Working directory: \`${cwd}\`"
  echo "- Raw log: \`${raw_log}\`"
  echo "- Command exit: ${COMMAND_STATUS}"
  echo "- Check exit: ${CHECK_STATUS}"
  echo "- Summary: ${summary}"
  echo
  echo "## Command"
  echo
  echo '```bash'
  echo "$command_string"
  echo '```'
  if ((${#check_cmd[@]})); then
    echo
    echo "## Check"
    echo
    echo '```bash'
    echo "$check_string"
    echo '```'
  fi
  if ((include_full_log)); then
    echo
    echo "## Full Log"
    echo
    echo '```text'
    cat "$raw_log"
    echo '```'
  elif ((include_tail)); then
    error_lines="$(grep -Ei 'nodeexecutionerror|traceback|exception|could not run node|crashfile|segmentation fault|out of memory|killed|permission denied|no such file|not found|(^|[[:space:]])(error|failed|failure)([[:space:]:]|$)' "$raw_log" | tail -n 40 || true)"
    if [[ -n "$error_lines" ]]; then
      echo
      echo "## Error Lines"
      echo
      echo '```text'
      echo "$error_lines"
      echo '```'
    fi
    echo
    echo "## Log Tail"
    echo
    echo '```text'
    tail -n "${RUN_RECORD_TAIL_LINES:-120}" "$raw_log"
    echo '```'
  fi
} > "$record"

echo "Run record saved: $record"
if ((publish)); then
  if ! python3 "${scriptdir}/publish_run_logs.py" --project "$PROJECT_ROOT" --record "${record##*/}"; then
    echo "PUBLISH FAILED: run exit $run_status; local record retained. Retry upload only:" >&2
    printf 'python3 %q --project %q --record %q\n' "${scriptdir}/publish_run_logs.py" "$PROJECT_ROOT" "${record##*/}" >&2
    if ((run_status == 0)); then exit 1; fi
  fi
fi
exit "$run_status"
