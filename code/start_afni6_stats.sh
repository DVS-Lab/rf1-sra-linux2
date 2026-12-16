#!/usr/bin/env bash
# Launch from the production root, using code from a pinned Git archive.
set -euo pipefail
umask 0000
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export GIT_TERMINAL_PROMPT=0
here=$(cd "$(dirname "$0")" && pwd)
stamp=$1
rev=$2
python=/ZPOOL/data/tools/anaconda/tug87422/envs/tedana-26.0.3/bin/python
[[ -f code/run_logged.sh && -d work && -x "$python" ]] || {
  echo "Expected Linux2 project root and analysis Python"; exit 1;
}
exec 8>>work/.afni6-stats.lock
flock -n 8 || { echo "Another AFNI6 statistics batch is running"; exit 1; }
echo "Stats code: $here at $rev"
df -h derivatives
status=0
for family in wave2 ugr socdoors trust sharedreward; do
  echo "Starting $family: $(date)"
  rc=0
  bash code/run_logged.sh --label "$stamp-$family" --include-full-log --publish -- \
    env AFNI6_STATS_REV="$rev" "$python" -u "$here/run_afni6_stats.py" "$family" \
      --project "$PWD" --jobs 16 --l2-jobs 3 --launch || rc=$?
  echo "$family exit (including log publication): $rc"
  if (( rc != 0 )); then status=1; fi
done
echo "AFNI6 STATS EXIT: $status"
exit "$status"
