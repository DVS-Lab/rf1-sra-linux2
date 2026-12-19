# December BOLD migration and QC refresh

Use the Linux2 December checkout (1c60f1de or compatible) with no other MRIQC
or QC writers. The [baseline audit](../logs/records/20261218-231225_11203-visit-qc-20261218-231225.md)
found 2,437 missing echo-2 metrics in 2,809 eligible runs. The job selects
empty BOLD visits only, using all magnitude echoes as in the existing
participant workflow. The limit is simultaneous visits, not single CPU cores.
No structural, diffusion, group MRIQC, AFNI, TEDANA or FEAT jobs are launched.

```bash
(
set -euo pipefail
umask 0000
cd /ZPOOL/data/projects/rf1-sra-linux2
if pgrep -af '[m]riqc_batch.py --jobs|[m]riqc26.py participant|[m]igrate_bold_qc.py|[r]un_mriqc.sh --sublist'; then
  echo "STOP: another MRIQC batch is active"; exit 1
fi
git fetch origin main
REV=$(git rev-parse origin/main)
DIR=$(mktemp -d "$PWD/work/mriqc-migrate.XXXXXXXX")
git archive "$REV" code/migrate_bold_qc.py | tar -x -C "$DIR"
PY=/ZPOOL/data/tools/anaconda/tug87422/envs/tedana-26.0.3/bin/python
export PATH="$(dirname "$PY"):$PATH"
command -v apptainer
test -s /ZPOOL/data/tools/mriqc-26.1.1.sif
df -h derivatives /ZPOOL/data/scratch
mkdir -p logs/runs
STAMP=mriqc26-refresh-$(date +%Y%m%d-%H%M%S)
LOG="$PWD/logs/runs/$STAMP.nohup.out"
export GIT_TERMINAL_PROMPT=0 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
nohup setsid -f -w bash code/run_logged.sh \
  --label "$STAMP" --include-full-log --publish -- \
  env PYTHONPATH="$PWD/code" MIGRATION_REV="$REV" \
  "$PY" -Bu "$DIR/code/migrate_bold_qc.py" --jobs 4 \
  </dev/null >"$LOG" 2>&1 &
echo "Log: $LOG"
sleep 5
tail -20 "$LOG"
)
```

Relaunch the same block after a stop. Completed visits are verified and skipped.
Partial or stale native or exported metrics are held, not overwritten. The
first worker failure cancels queued visits and lets active workers finish.
Check the indicated work directory for the affected visit's log. Do not start
another MRIQC batch during migration. The normal live resize command does not
apply to this fixed-size job.

The job refuses a changed cohort count, more than 2,437 absent runs or any
unresolved gaps at promotion. It stages and checks the run report, backs up
the prior qc/ tree under work/, installs the canonical reports and verifies
both run and scanner-era QC. Flags remain task/session-specific; no sample
decisions are made. Only the run record is automatically published. Review
tracked qc/ changes separately after COMMAND EXIT: 0 and successful publication.
