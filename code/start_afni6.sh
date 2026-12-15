#!/usr/bin/env bash
# Run in the foreground inside tmux. Each stage publishes its own outcome.
set -euo pipefail
umask 0000
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
python=/ZPOOL/data/tools/anaconda/tug87422/envs/tedana-26.0.3/bin/python
stamp="$(date +%Y%m%d-%H%M%S)"

echo "Starting Wave 2 checks and activation; verified fits will be reused."
l1=0
bash code/run_logged.sh --label "wave2-afni6-l1-$stamp" --include-full-log --publish -- \
  "$python" -u code/run_wave2_afni6_l1.py --jobs 10 --launch --prepare-l2 || l1=$?

# AFNI image coverage is independent of EVs, model estimability and FEAT.
echo "Checking AFNI inputs for both sessions and all tasks."
cohort=0
bash code/run_logged.sh --label "cohort-afni6-inputs-$stamp" --include-full-log --publish -- \
  "$python" -u code/build_afni6_inputs.py --jobs 16 || cohort=$?
echo "Wave 2 L1 / L2 preparation exit: $l1; cohort AFNI input exit: $cohort (includes publication)."
(( l1 == 0 && cohort == 0 ))
