# October TEDANA cohort: preservation and dry-run review

**Status: HOLD, not approval to remove any file.** The only experiment in scope is
`derivatives/tedana-audit/cohort-pca-v1/` under `/ZPOOL/data/projects/rf1-sra-linux2`.
Not production TEDANA, its confounds, the earlier sentinel benchmark or the
downstream imaging analyses. This is not a new denoising run.

## December 19 closeout — metadata explained, retirement still on hold

The dry run finished at 16:16 UTC. All 176 shards verified (602,408 retained
files, 2,781 paired runs), with 520,723 experimental NIfTIs inventoried by
metadata only. Seven sibling scans completed without a flagged reference.
Preservation receipt SHA-256:
`ce3d18911cd97a8d64e82dc7aa8b9f71da880c8d2025810408340229792875f7`.

**31/31 protected differences reconciled for this snapshot.** The live files
still matched the dry-run observations. This disposition supplements the
original receipts; it is not a verifier exception for future changes.

- Both current BIDS participant files matched, by SHA-256, the unique
  backup of each with the October size and nanosecond mtime. The October
  and December applied builds both passed with 352 rows and identical TSV
  digests. These two differences were timestamps only.
- All 29 live QC files matched the exact Git bytes in `587162a8`.
  All 29 pre-refresh blobs in `fc4013a7` matched the historical sizes.
  Comparing those Git versions, nine files were identical and 20 changed.
  The [October 25 refresh](../logs/records/20261025-121138_qc-afni-smoothness-20261025-121138.md)
  passed canonical and scanner-era checks. Both tables went from 2,781 to
  2,786 runs: five additions (two Doors, two UGR, one Social Doors), no
  removals, four changed existing rows (two Doors, one Social Doors, one
  UGR). No Shared Reward rows changed. No rollback or new exclusions.

The compact archive remains on ZPOOL. Budget at least 100 GiB plus
headroom elsewhere (~104 GB logical, not the compressed allocation).
An independent authorized copy and restore check, owner approval and
fresh consumer checks remain outstanding. No image removal authorized.
For Shared Reward, use the [existing production handoff](https://github.com/DVS-Lab/sharedreward-aging/blob/main/docs/COOPER_ANALYSIS_HANDOFF.md);
the storage review does not require model refits.

## Check the December 19 Linux2 jobs

The copy and scoped dependency scan were launched independently with
`nohup setsid -f -w`. A detached waiter checks for both receipts every
30 seconds for up to nine hours from 08:36 Eastern, then runs the full dry
run, or stops on timeout. No laptop or live SSH session is needed. The
timeout is for the prerequisites, not the duration of the final verification.
No aggregate counts from this new run should be treated as final until the
receipts have been checked.

```bash
cd /ZPOOL/data/projects/rf1-sra-linux2
d=work/tedana-retirement-v1
tail -n 8 "$d"/{freeze,links,verify}-*.log
find "$d/shards" -name complete.json | wc -l
find "$d" -maxdepth 2 -type f \( -name preservation.json -o -name links.json -o -name verified.json -o -name dry-run.json \)
```

Expect 176 completed shards, a top-level preservation receipt, a separate
dependency report, and finally **DRY RUN COMPLETE: HOLD** with a dry-run
receipt. A count alone, a verified subset, a stale log or a file named
`complete.json` is not success. Check for traceback, timeouts, missing
steps and review flags. Inspect **only the new run's** private summary:

```bash
python3 -B - <<'PY'
from pathlib import Path
import json
root = Path("work/tedana-retirement-v1")
for d in sorted(root.glob("dry-run-*")):
    print(d)
    for name in ("verified.json", "dry-run.json"):
        p = d / name
        if not p.exists():
            print(name, "not complete")
            continue
        result = json.loads(p.read_bytes())
        for key in ("archive", "repair", "status", "conditions", "deletion_authorized"):
            if key in result:
                print(key, result[key])
PY
```

## What is frozen

The [October installer](install-reviewed-repairs.md) proved at installation
that the repairs did not alter the completed experiment. Its original
[run record](../logs/records/20261025-094314_reviewed-install-v3-20261025-094314.md)
and `work/reviewed-install-archive-v1/installation.json` remain untouched.
The latter's SHA-256 is pinned in the code. Its cohort tree is an absolute
path, size and nanosecond mtime inventory, **not** image content hashes.
The old checker requires exact tree equality. Do not invoke the old cohort
runner, revise the receipt or change the old checker. Its live inputs have
changed. The old benchmark validation describes pre-repair data.

On December 19 the reference check matched all 972 installed files and
902 archived entries (893 hashes and nine link texts). Exactly one
experiment run overlaps the repairs (11935, Social Doors run 1). All 11
pre-repair inputs still matched the archived hashes. **Keep that independent
repair archive in place**; the compact archive is not its replacement.
The 29 QC and two BIDS snapshot differences observed in December are not
proof of corruption or equivalence. They already predate the preservation
run and require separate review. The verifier reports them without
claiming the October snapshot still passes.

## Archive contract

- The [builder](../code/freeze_tedana.py) groups the 1,123,131 original
  regular files by job, including failed attempts and all root files.
  **602,408 non-NIfTIs** (~95.82 GiB original allocation) go into
  standalone tar shards. Each contains all file contents, including logs,
  figures, JSON, scripts, HTML, tables, the original lock file's bytes and
  reports. The archive is for content, not live lock identity or restoring
  permissions. Original nanosecond mtimes are in JSON, not tar headers.
- **520,723 experimental NIfTIs** (~10.52 TiB allocated) are retained in
  place and inventoried as `hold_image`. No new image hashes or image copies.
  Per-fit historical optcom data hashes are retained, not recomputed. Reads
  of the separate installed/archived repair payloads are for existing repair
  hash checks only. No full image-equivalence claim.
- The builder enters the existing repair and cohort locks, refuses drift,
  links and unexpected objects, and writes only outside the experiment.
  It reads back the retained content, hashes each tar and inventory,
  seals batches individually, then anchors all receipts in
  `preservation.json`. Paths are relative to the cohort root within the tar.
  Private outputs stay in ignored storage; inherit Linux2 umask 0000.
  No existing ownership, permissions or originals are changed.
- The [verifier](../code/audit_tedana_retirement.py) checks the pinned
  installation and lineage, repair payloads and protected snapshot drift;
  recomputes archive checksums, inventories and available original per-fit
  hashes, checks stored optcom digest agreement across methods, and replays
  [the era table](../logs/records/20261120-102748_tedana-era-results-20261120-102748.md)
  from archived content. Expect 2,781 paired runs / 8,343 method receipts.
  `verified.json` anchors supporting evidence and the exact
  `images-on-hold.jsonl` report. This is **not** a removal manifest.
- The dry run also checks current original membership and stamps, hard
  links, visible process references, seven sibling projects and named
  handoff records. `external-evidence.json` pins Shared Reward nuisance
  report hashes and two separate RF1 denoising handoffs in place, not
  copies or evidence that experiments are interchangeable. Preserve those
  projects, fitted inputs, model and contrast definitions, estimates and
  uncertainties independently. Review which comparisons are needed with
  their owners before any archival decision.
- The separate dependency scan uses local tracked Git text in code,
  config, templates, resources and runlists plus filesystem links in code,
  derivatives, templates, masks and resources. It is not exhaustive:
  other workspaces, dynamically built paths, notebooks, untracked scripts,
  hidden processes and other accounts may have dependencies. Scan times
  and exceptions are recorded. Recheck before any future action.

## Recheck or recover without editing the originals

Use the project root and the shared Python 3.11 environment. The original
pinned tools were staged from Git into ignored storage to avoid changing a
working Linux2 checkout. Archive creation used revision `f7bbf36a`; QA
used `42c56d89`. Do not run concurrent writers. After investigating any
interruption, rerunning the same builder verifies and reuses sealed shards.
Partial files stay untouched; fresh shard attempts use distinct names.
A corrupt seal, changed original, unexpected link or failed check is a stop,
not permission to remove or replace evidence.

```bash
cd /ZPOOL/data/projects/rf1-sra-linux2
d=work/tedana-retirement-v1
py=/ZPOOL/data/tools/anaconda/tug87422/envs/sharedreward-phase0/bin/python
qa="$d/tools-42c56d89b7c15e83529f26ed59293a2c040292bb/code/audit_tedana_retirement.py"
umask
# Only after receipt publication. Record the digest separately for comparison.
sha256sum "$d/preservation.json"
# Set anchor to that previously verified digest, not an untrusted new one.
"$py" -B "$qa" verify --anchor "${anchor:?supply previously recorded digest}"
```

Verification writes a new uniquely named report, not new experiment files.
The verify mode does not need the original image payloads; it still needs
the repair archive, installed data, original lock paths, Git log records
and pinned code. Use `dry-run --anchor "$anchor"` to additionally require the
entire original experiment and repeat dependency checks. For long commands
use a fresh log and detached session, never overwrite an old log.

**No deletion implementation.** Same-pool bundles are not independent backups.
Before any later proposal, independently back up and restore-test retained
evidence on authorized storage, record trusted hashes elsewhere, resolve
snapshot differences and downstream dependencies, obtain lab and retention
approval and review exact targets. Original image-level reanalysis would no
longer be possible from the compact archive alone. No retirement approval is
implied by a successful dry run.
