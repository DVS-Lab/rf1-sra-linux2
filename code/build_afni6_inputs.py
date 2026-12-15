#!/usr/bin/env python3
"""Verify the complete AFNI target-6 input inventory without changing task eligibility."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import json
import os
from pathlib import Path
from statistics import median
import sys

import audit_task_availability as audit
import evaluate_smoothness_6mm as smooth
import measure_cohort_smoothness as measure
import run_wave2_afni6_l1 as wave
from run_wave2_afni6_l1 import require


REGISTRY = "derivatives/afni6-v1"


def december_keys(root):
    keys = audit.indexed(measure.read_tsv(root / wave.FINISH / "qc/run_qc.tsv"))
    counts = {spec[:5]: int(spec[-1]) for spec in wave.SPECS}
    expected = {(sub, "02", task, str(number)) for sub, count in counts.items()
                for task in ("doors", "socialdoors", "ugr")
                for number in range(1, 1 + (count if task == "ugr" else 1))}
    require(len(expected) == 19 and expected == {k for k in keys if k[0] in counts and k[1] == "02"},
            "Unexpected December inventory; require the exact 19 acquired runs")
    return expected


def historical(root):
    original = root / wave.EVALUATION
    saved = json.loads((original / "plan.json").read_text())
    require(saved["project"] == str(root) and saved["target_mm"] == smooth.TARGET,
            "Cohort evaluation belongs to a different project or smoothing target")
    # The original cohort-wide inventory is intentionally out of date. Check each
    # old run against the live BOLD and mask rather than replacing its frozen plan.
    baseline = Path(saved["baseline"])
    require(measure.digest(baseline / "plan.json") == saved["baseline_plan_sha256"],
            "Historical baseline plan changed")
    data = json.loads((baseline / "plan.json").read_text())
    rows = audit.indexed(saved["rows"])
    require(all(r["evaluation_action"] in ("smooth", "source_excluded") for r in rows.values()),
            "Unexpected historical action; inspect the evaluated cohort")
    return saved, data, rows


def reconcile(rows, prior, wave_keys):
    current = audit.indexed(rows)
    old = {k for k, r in prior.items() if r["evaluation_action"] == "smooth"}
    new = set(wave_keys)
    active = {k for k, r in current.items() if r["status"] != "source_excluded"}
    require(not (set(prior) & new), "Ambiguous AFNI source: overlapping inventories")
    require(active == old | new and active,
            f"Inventory changed: {len((old | new) - active)} missing/now excluded, "
            f"{len(active - (old | new))} unreviewed additions; no partial inventory released")
    bad = [k for k in sorted(active) if current[k]["status"] != "ready"]
    require(not bad, f"Unavailable or ambiguous live inputs: {bad[:10]}")
    return {k: current[k] for k in sorted(active)}


def verify_one(root, row, previous, saved, baseline, contract):
    name = measure.label(row)
    if previous is not None:
        require(all(previous[f] == row[f] for f in ("input_bold", "input_mask")),
                f"{name}: historical source paths differ")
        before, hashes, receipt = smooth.baseline_result(Path(saved["baseline"]), baseline, row,
                                                         hash_inputs=True)
        require(hashes == previous["input_hashes"] and receipt == previous["baseline_receipt_sha256"]
                and before == previous["before"], f"{name}: historical baseline changed")
        directory = root / wave.EVALUATION
        after = smooth.verify_run(directory, dict(row, input_hashes=hashes), contract)
        image = smooth.result_path(directory, row) / smooth.image_name(row)
        initial, achieved = float(before["classic_fwhm_combined"]), float(after["classic_fwhm_combined"])
        source = "historical"
    else:
        # Same path and receipts as the December activation worker, even if it has
        # not reached FEAT yet. No EV or nuisance data are needed for smoothing.
        image, initial, achieved = wave.smooth_input(root / wave.INPUTS, row, contract, check_band=False)
        source = "wave2"
    require(image.resolve() == image, f"{name}: redirected AFNI output")
    receipt_path = image.parent / "receipt.json"
    receipt = json.loads(receipt_path.read_text())
    result = {k: row[k] for k in (*measure.KEYS, "software_era")}
    return dict(result, source=source, original=row["input_bold"], mask=row["input_mask"],
                bold=str(image), sha256=receipt["output_sha256"], before_mm=initial, after_mm=achieved,
                outside_band=not smooth.LOWER <= achieved <= smooth.UPPER,
                afni_target_mm=smooth.TARGET, feat_smoothing_mm=0)


def report(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[r["session"], r["task"]].append(r)
    for (session, task), group in sorted(groups.items()):
        before = median(r["before_mm"] for r in group)
        after = [r["after_mm"] for r in group]
        print(f"ses-{session} {task}: {len(group)} runs; classic median {before:.3f} -> "
              f"{median(after):.3f} mm; range {min(after):.3f}-{max(after):.3f}; "
              f"outside band {sum(r['outside_band'] for r in group)}")


def build(root, excluded, jobs, wave_keys):
    state = root / REGISTRY
    require(state.resolve() == state and (root / wave.INPUTS).resolve() == root / wave.INPUTS,
            "Refusing redirected AFNI output roots")
    state.mkdir(parents=True, exist_ok=True)
    saved, baseline, prior = historical(root)
    rows = measure.inventory(root, excluded)
    active = reconcile(rows, prior, wave_keys)
    contract = wave.setup_afni(root, root / wave.INPUTS)
    print(f"Verifying {len(active)} active runs across all tasks/sessions; "
          f"{len(rows) - len(active)} source-excluded. No age or imaging-QC filtering.", flush=True)
    results, failures = {}, []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = {pool.submit(verify_one, root, row, prior.get(k), saved, baseline, contract): k
                   for k, row in active.items()}
        for i, future in enumerate(as_completed(pending), 1):
            key = pending[future]
            try:
                results[key] = future.result()
            except Exception as exc:
                failures.append(key)
                print(f"FAILED {key}: {exc}", flush=True)
            if i % 100 == 0:
                print(f"Verified {len(results)}/{len(active)}; failures {len(failures)}", flush=True)
    require(not failures and results.keys() == active.keys(),
            f"{len(failures)} failures; not replacing the last complete inventory")
    require(rows == measure.inventory(root, excluded), "Live inputs changed during verification")
    complete = [results[k] for k in active]
    report(complete)
    path = state / "inputs.tsv"
    tmp = state / "inputs.tsv.tmp"
    audit.write_table(tmp, complete)
    os.replace(tmp, path)
    print(f"CHECK PASSED: {len(complete)} AFNI target-6 images, {dict(Counter(r['source'] for r in complete))}. "
          f"Technical inventory only, NOT an inclusion list: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=10)
    args = parser.parse_args()
    if not 1 <= args.jobs <= 48:
        parser.error("--jobs must be 1 to 48")
    os.umask(0)
    os.environ["PATH"] = wave.AFNI_BIN + ":" + os.environ["PATH"]
    root = wave.ev.PROJECT_ROOT
    excluded = Path(os.environ.get("SOURCEDATA_EXCLUSIONS_ROOT", wave.ev.DEFAULT_EXCLUSIONS_ROOT))
    try:
        with (root / "work/.wave2-intake.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            measure.LOCK_FDS = smooth.LOCK_FDS = (lock.fileno(),)
            build(root, excluded, args.jobs, december_keys(root))
    except Exception as exc:
        print(f"CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
