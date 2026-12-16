#!/usr/bin/env bash
# Private review sheet with a separate row for each T1w and FLAIR acquisition.
set -euo pipefail
umask 077
scriptdir="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
source "$scriptdir/pipeline_common.sh"
rf1_load_config
[[ $# -eq 1 ]] || { echo "Usage: bash code/flair-metrics.sh SUBJECT_LIST" >&2; exit 2; }
rf1_require_file "$1"
rf1_read_subjects "$1" | python3 -B "$scriptdir/mriqc26.py" review
