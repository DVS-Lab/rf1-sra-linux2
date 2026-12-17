# AFNI target-6 activation variants

Use the Linux2 production checkout and the existing four sibling task
checkouts. No change to legacy fits, the TEDANA experiment, frozen paper
handoffs, or scientific eligibility. No PPI, subtraction, or L3. Do not
update the task checkouts during processing.

## Run-specific timing

**Deployment:** leave the December rebuild and queued UGR recovery on their
original revisions. Wait for both launchers and their log publication to finish
before updating Linux2 and all four sibling task checkouts together. Frozen
task-code manifests are version-specific: never edit them to resume an old
batch on new code. The recovery instructions below describe the original
pinned jobs, not a post-update relaunch.

New L1 designs obtain TR and volume count from the actual run. Task renderers
compare the analysis NIfTI with the raw BIDS echo-2 magnitude NIfTI and
`RepetitionTime` in its JSON; the AFNI path also checks fMRIPrep and the final
target-6 image. The rendered design must match before `feat_model` and the
finished design must match before reuse. A consistent nonstandard TR is valid;
never infer it from a protocol name. This does not modify older fits or change
which runs are eligible.

The [December 16 header and design audit](../logs/records/20261216-233037_10817-acquisition-timing-20261216-233037.md)
found one exception among 2,818 raw runs: 10817 ses-01 UGR run 1 has 54 slices,
18 timing groups and a 1.710 s TR despite the TR1615 label. The older 5 mm
activation fit used 1.615 s for 240 volumes. Do not reuse that fit; the
separate recovery targets the AFNI variant only. Check historical PPI/nPPI
designs before reuse, especially Doors/Social Doors nPPI templates that specified
1.750 s. A template value alone does not establish that a fit was run.

## Launch or resume

From a Linux2 login shell with Git credentials and FSL available:

```bash
(
set -euo pipefail
umask 0000
cd /ZPOOL/data/projects/rf1-sra-linux2
git fetch origin main
REV=$(git rev-parse origin/main)
mkdir -p work logs/runs
RELEASE=$(mktemp -d "$PWD/work/afni6-stats-code.XXXXXXXX")
git archive "$REV" code | tar -xf - -C "$RELEASE"
STAMP=afni6-stats-$(date +%Y%m%d-%H%M%S)
LOG="$PWD/logs/runs/$STAMP.nohup.out"
nohup setsid -f -w bash "$RELEASE/code/start_afni6_stats.sh" "$STAMP" "$REV" \
  </dev/null >"$LOG" 2>&1 &
echo "Detached waiter PID=$! log=$LOG"
sleep 4
tail -20 "$LOG"
)
```

The coordinator holds a nonblocking batch lock and each stage locks out Wave 2
intake. Each family runs separately, with up to 16 L1 workers or 3 L2 workers,
one numerical thread each. The production log wrapper publishes one record to
origin/main on each normal exit (including failures). Its Git header describes
the live checkout; the command's `AFNI6_STATS_REV` identifies the runner.
The stage records, not individual FEAT logs or outputs, are shared.

```bash
cd /ZPOOL/data/projects/rf1-sra-linux2
LOG=$(ls -1t logs/runs/afni6-stats-*.nohup.out | head -1)
tail -15 "$LOG"
grep -E 'CHECK (PASSED|FAILED)|PUBLISHED|exit \(including|AFNI6 STATS EXIT' "$LOG"
```

Require five passed stages and five published records, ending with
`AFNI6 STATS EXIT: 0`. If publication alone fails, use the exact
`python3 code/publish_run_logs.py --project ... --record ...` retry printed
in the log. The launcher never updates the checkout. A repeat verifies
inputs, designs and completed products before reuse; unverified/changed
directories stop the affected work and are preserved for review.

## Scope

The verified December 15 inventory is 2,786 historical and 19 December
images. The following are **planning counts** from that historical inventory,
not a guarantee of estimability, completed fits, or final paper Ns:

| Family | Historical L1 candidates | Possible L2 means | L1 only |
| --- | ---: | ---: | ---: |
| UGR model 3 | 723 | 347 | 29 |
| Social Doors and Doors model 1 | 738 | 367 | 4 |
| Trust model 1 | 647 | 304 | 39 |
| RF1 Shared Reward phase-resolved model 1 | 655 | 309 | 37 |

1. First verify the December 19 L1 receipts and exact staged L2 designs.
   Fit four UGR and five Social Doors/Doors fixed-effects means; 11177
   has only one UGR run. Nothing refits those 19 L1s.
2. Historical activation uses the BIDS roster, same-session keys, both
   available visits, and no age or statistical QC cutoff. Keep source
   exclusions, the [behavioral source holds](behavior-source-repairs.md),
   [missing decision EVs and short-run hold](no-tedana-unselected-reconciliation.md),
   manual holds, and non-include dispositions. Use exactly the reviewed
   Shared Reward manifest as the upper bound, retaining 10657 r2 only and
   both repaired 10668 runs. Match Trust keys to its 647 structural passes.
   Trust technical fits do not adjudicate the
   [historical validity questions](historical-tracker-reconciliation.md).
3. Recheck AFNI, original BOLD and mask hashes. Generate EVs from current
   events into isolated staging. Use fMRIPrep motion, FD, available first
   six aCompCor components, cosine and nonsteady-state columns only.
   Validate each design with feat_model before launching its FEAT fit.
   Input is already targeted to 6 mm; `sm-0` means no further FEAT smoothing.
   Measurements outside the descriptive band do not exclude a run.
4. Pair runs 1 and 2 (or Social Doors and Doors, in that order) only
   within participant and session. Verify all expected COPEs and the [1,1]
   mean design. Apply the Shared Reward task's existing empty-neutral policy;
   empty neutral contrasts are not validated for inference. A failed L1
   blocks its pair and results in a nonzero family exit, even when other
   fits succeed. Do not interpret a technical failure as a single-run visit.

## Shared Reward L2 recovery (December 17)

The [original batch](../logs/records/20261217-014453_afni6-stats-20261216-091249-sharedreward.md)
verified 655 L1s. Of 309 pairs, 177 completed, three reached the post-fit
signature check (11435, 11440, 11451), and 129 never started. Do not rerun
the full launcher. The original error did not identify the changed file.
The [timing update](https://github.com/DVS-Lab/rf1-sra-sharedreward/commit/61cbbd124db030f679de1f2befd1b5750ab5dd43)
changed two previously frozen L1 scripts but neither activation template.

The recovery compares the seven original fingerprints with task revision
`171054f`, reports actual drift, and loads its phase validator and contrast
crosswalk in isolation. Only `L1stats.sh` and `phase_resolved_activation.py`
can differ from their original signatures, and only with the original bytes
or the exact timing update. All data, EVs, designs, parent receipts, pairings
and other task files still have to verify. Neither live checkout is updated.

```bash
(
set -euo pipefail
umask 0000
cd /ZPOOL/data/projects/rf1-sra-linux2
git fetch origin main
git -C ../rf1-sra-sharedreward fetch origin main
REV=$(git rev-parse origin/main)
PY=/ZPOOL/data/tools/anaconda/tug87422/envs/tedana-26.0.3/bin/python
test -x "$PY"
mkdir -p work logs/runs
RELEASE=$(mktemp -d "$PWD/work/sharedreward-l2.XXXXXXXX")
git archive "$REV" code | tar -xf - -C "$RELEASE"
test -f "$RELEASE/code/recover_sharedreward_l2.py"
STAMP=sharedreward-l2-recovery-$(date +%Y%m%d-%H%M%S)
LOG="$PWD/logs/runs/$STAMP.nohup.out"
nohup setsid -f -w bash code/run_logged.sh --label "$STAMP" --include-full-log --publish -- \
  env AFNI6_STATS_REV="$REV" GIT_TERMINAL_PROMPT=0 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
  MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 \
  "$PY" -Bu "$RELEASE/code/recover_sharedreward_l2.py" --project "$PWD" --jobs 3 --launch \
  </dev/null >"$LOG" 2>&1 &
echo "Detached waiter PID=$! log=$LOG"
sleep 5
tail -20 "$LOG"
)
```

Without `--launch`, only preflight runs. With it, no derivative writes
occur until the whole plan passes. The three interrupted fits must exist and
pass design, parent, product and non-neutral map validation before their missing
success receipts can be recorded without replacing any files. Only absent
outputs from the 129 never-started keys are eligible for FEAT. On repeat,
verified receipts are reused. Unknown partial outputs stop the recovery;
do not delete them or edit the frozen plan. Success requires
`CHECK PASSED: Shared Reward activation L1=655, L2=309, single L1=37`
and `PUBLISHED` in the launcher log. Retry publication alone if needed.
No L1, nPPI, single-run, QC or exclusion changes.

[Trust verification](../logs/records/20261217-081936_trust-11201-model-review-20261217-081936.md)
also passed: 646 successful L1s plus the one model limitation below.

## Trust model-1 reconciliation (December 17)

The [Trust batch](../logs/records/20261216-182637_afni6-stats-20261216-091249-trust.md)
verified 646 L1s and all 304 possible L2 pairs. The sole failed run was
11201 ses-01 Trust run 1, before FEAT. Its [structural pass](../qc/trust_analysis/run_eligibility.tsv)
certifies conversion, not the presence of every condition required for a fit.

Historical raw run 0 reproduced the audited events SHA-256 exactly. Of 42
scheduled trials, 30 were explicitly unrun, one was interrupted and 11 had
decision records (nine responses and two misses). Both stranger outcomes were
defections. No observed event can populate EV9, `outcome_stranger_recip`.
The activation template gives that EV nonzero weight in COPEs 9, 10 and 12.
This is not a TR problem (280 volumes at 1.615 s). Do not invent an event,
use a zero estimate as a measured contrast or claim the other contrasts have
passed a reduced-model fit. There is no second Trust run for this visit.

Future AFNI6 activation plans report this exact event digest and model as
held before dispatch. Changed events or contrast definitions require review.
This does not change the 647-run structural roster, another task/session, or
the original failure record. No refit is needed for the full model.

To check the private error log and original L1 status against that roster,
run from Linux2 without updating the working tree. This only publishes a
supplementary run record; it never starts FEAT or takes a processing lock.

```bash
(
set -euo pipefail
umask 0000
cd /ZPOOL/data/projects/rf1-sra-linux2
git fetch origin main
REV=$(git rev-parse origin/main)
bash code/run_logged.sh --label trust-11201-model-review --include-full-log --publish -- \
  bash -euo pipefail -c 'git show "$1:code/review_trust_11201.py" | python3 -' _ "$REV"
)
```

## Targeted UGR recovery (December 16)

Both findings occurred **before** FEAT fitting. The task checkout is
frozen; do not pull it or edit its template. No participant or imaging
exclusion is implied.

* 10817 session 01 UGR 1: [historical timing audit](../qc/tedana_audit/current_runs.tsv)
  records 240 volumes at 1.710 s, not the model-3 default 1.615 s.
  This is a 22.8 s difference in modeled duration. Only render a
  non-default UGR TR when the BIDS echo-2 sidecar and raw, fMRIPrep and
  AFNI headers agree. Fit only the approved 17-contrast single-run L1.
  There is no second UGR input for this visit. Other tasks are unchanged.
* 11031 session 01 UGR 1: all 48 trials responded. Each of the three
  social/high (endowment 32) trials has offer 3. Its centered EV6 is
  identically zero, **not** a timing mismatch. Do not replace it with
  artificial variation or accept zeroed contrast weights from feat_model.
  The task template uses EV6 in COPEs 6, 11, 12, 14, 15 and 17.
  Matched source events and synthetic nuisance columns yielded 11
  estimable run-1 contrasts and 17 for run 2. The isolated Linux2 check
  tests the intended weights against the live design including nuisance
  columns and intercept. It verifies the existing run-2 fit, but does
  not fit run 1, pool the two runs, or select a downstream run policy.

The historical raw UGR numbers 0 and 1 correspond to BIDS runs 1 and 2.
Regenerated event-file hashes matched the [events audit](../qc/events/results/run_response_qc.tsv).
The recovery checks the same hashes. It waits for both original locks,
preserves the original failed status for provenance and writes a separate
`derivatives/afni6-stats-v1/ugr/recovery/ugr-resolution.json`. The
original launcher will still report a nonzero exit for UGR. Check other
family records independently. A partial or changed FEAT directory is not
overwritten. This is not a request to rerun the full launch.

```bash
(
set -euo pipefail
umask 0000
cd /ZPOOL/data/projects/rf1-sra-linux2
git fetch origin main
REV=$(git rev-parse FETCH_HEAD)
DIR=$(mktemp -d "$PWD/work/ugr-recovery.XXXXXXXX")
git archive "$REV" code | tar -xf - -C "$DIR"
STAMP=ugr-recovery-$(date +%Y%m%d-%H%M%S)
LOG="$PWD/logs/runs/$STAMP.nohup.out"
PY=/ZPOOL/data/tools/anaconda/tug87422/envs/tedana-26.0.3/bin/python
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export GIT_TERMINAL_PROMPT=0
nohup setsid -f -w bash code/run_logged.sh --label "$STAMP" --include-full-log --publish -- \
  env AFNI6_STATS_REV="$REV" "$PY" -u "$DIR/code/run_afni6_stats.py" ugr-recovery \
  --project "$PWD" --launch </dev/null >"$LOG" 2>&1 &
echo "Detached waiter PID=$! log=$LOG"
sleep 4
tail -12 "$LOG"
)
```

## Locations

- Registry: `rf1-sra-linux2/derivatives/afni6-v1/inputs.tsv`.
- December: `rf1-sra-linux2/derivatives/wave2-no-tedana-afni6-v1/` and
  `derivatives/fsl-wave2-no-tedana-afni6-v1/` in UGR and Socdoors.
- Historical: `rf1-sra-linux2/derivatives/afni6-stats-v1/<family>/`
  holds per-run logs, EVs, confounds, designs, `l1-status.json` and
  `l2-preflight/plan.json`. The latter describes designs only, not completion.
- Historical FEAT outputs in each of `rf1-sra-ugr`, `rf1-sra-socdoors`,
  `rf1-sra-trust` and `rf1-sra-sharedreward`:
  `derivatives/fsl-no-tedana-afni6-v1/sub-*/ses-*/*_sm-0.feat` and
  `*_sm-0.gfeat`. Use verified receipts, not just directory presence.
  Existing and alternate fits must not be mixed in the same group model.
