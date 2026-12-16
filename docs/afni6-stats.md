# AFNI target-6 activation variants

Use the Linux2 production checkout and the existing four sibling task
checkouts. No change to legacy fits, the TEDANA experiment, frozen paper
handoffs, or scientific eligibility. No PPI, subtraction, or L3. Do not
update the task checkouts during processing.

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
