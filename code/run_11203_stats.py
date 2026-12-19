#!/usr/bin/env python3
"""Activation for the verified 11203 Wave 2 visit only, separate from the 19-run plan."""
import argparse
import fcntl
import os
from pathlib import Path
import sys

import audit_task_availability as audit
import prepare_afni6_l2 as l2
import run_afni6_stats as stats
import run_no_tedana_l1 as base
import run_wave2_afni6_l1 as wave
import run_wave2_processing as processing
from run_wave2_afni6_l1 import require


SUB = "11203"
SPEC = "11203:2"
INTAKE = "work/wave2-11203-verified-20261217-151944"
FINISH = "work/wave2-finish-20261217-171747-192311"
KEYS = [(SUB, "02", task, run) for task, run in
        (("doors", "1"), ("socialdoors", "1"), ("ugr", "1"), ("ugr", "2"))]


def reviewed(root, excluded):
    require(excluded.is_dir(), "Source exclusion directory missing")
    finish = root / FINISH
    visits = processing.preflight(root, root / INTAKE, [SPEC], excluded)
    keys = wave.ev.reviewed_keys(root, finish, [SPEC], excluded)
    require(keys == KEYS, "Expected exactly four reviewed 11203 ses-02 runs")
    roster = wave.ev.read_tsv(root / "bids/participants.tsv")[1]
    require(sum(audit.normalize_id(r["participant_id"]) == SUB for r in roster) == 1,
            "Expected one 11203 MRI roster record")
    rows = audit.indexed(wave.ev.read_tsv(finish / "qc/run_qc.tsv")[1])
    for key in keys:
        stem = wave.measure.label(rows[key])
        require(rows[key]["qc_complete"] == "TRUE" and not rows[key]["missing_metrics"]
                and root / rows[key]["mriqc_json"] == processing.iqm(root, SUB, stem),
                f"{stem}: incomplete or unexpected staged QC source")
    processing.verify_products(root, visits)


def preflight(root, state, key, contract, locks):
    family = "ugr" if key[2] == "ugr" else "socdoors"
    repo = root.parent / f"rf1-sra-{family}"
    require(repo.resolve() == repo, f"Redirected task checkout: {repo}")
    provenance = stats.generate(root, state, repo, key, locks)
    paths = audit.input_paths(root, *key)
    original = paths["bold"]
    mask = original.with_name(original.name.replace("_desc-preproc_bold.", "_desc-brain_mask."))
    row = dict(zip(audit.KEY, key), input_bold=str(original), input_mask=str(mask))
    # Only per-run AFNI receipts join the prior Wave 2 tree. Its batch plans stay frozen.
    image = wave.smooth_input(root / wave.INPUTS, row, contract)
    job = wave.prepare(root, state, key, contract, variant=wave.VARIANT, staged_input=image)
    expected = 240 if key[2] == "ugr" else 218
    require(job["nvol"] == expected, f"{job['key']}: expected {expected} volumes")
    job["inputs"].extend(provenance)
    return wave.preflight_job(job, state, locks)


def freeze(path, plan):
    if os.path.lexists(path):
        require(not path.is_symlink() and stats.read(path) == plan, f"Conflicting plan preserved: {path}")
    else:
        base.write_json(path, plan)


def run(root, excluded, locks, launch):
    reviewed(root, excluded)
    inputs = root / wave.INPUTS
    state = inputs / "sub-11203_ses-02"
    require(state.resolve() == state, "Refusing redirected visit state")
    (state / "logs").mkdir(parents=True, exist_ok=True)
    print(f"Visit-specific EVs, confounds, designs and logs: {state}", flush=True)
    contract = wave.setup_afni(root, inputs)
    runs = wave.batch("PREFLIGHT", KEYS, lambda k: preflight(root, state, k, contract, locks), 4)
    runs.sort(key=audit.key)
    require([audit.key(j) for j in runs] == KEYS, "Unexpected L1 inputs")
    reviewed(root, excluded)
    pending = [j for j in runs if not wave.verify_ready(j)]
    freeze(state / "plan.json", dict(runs=runs, afni=contract))
    print(f"PREFLIGHT PASSED: 4/4; {len(runs) - len(pending)} verified L1s already complete. "
          "AFNI target 6 mm, FEAT 0 mm, no TEDANA regressors.", flush=True)
    if not launch:
        print("Preflight only; no fits launched.")
        return
    if pending:
        wave.batch("FEAT", pending, lambda job: wave.fit(job, state, locks), 4)
    require(all(wave.verify_ready(j) for j in runs), "Not all four L1 fits verified")
    print("L1 VERIFIED: 4/4 activation runs.", flush=True)
    reviewed(root, excluded)
    plan = l2.plan(state, runs, wave.VARIANT)
    jobs = {j["key"]: j for j in runs}
    pairs = plan["pairs"]
    expected = {"ugr": [runs[2]["key"], runs[3]["key"]],
                "socialdoors": [runs[1]["key"], runs[0]["key"]]}
    require(not plan["single_ugr"] and len(pairs) == 2 and
            {p["task"]: p["input_keys"] for p in pairs} == expected, "Unexpected L2 pairing")
    freeze(state / "l2-preflight/plan.json", plan)
    for pair in pairs:
        stats.execute_l2(pair, jobs, state, locks, False)
    for pair in pairs:
        status = stats.execute_l2(pair, jobs, state, locks, True)
        require(stats.execute_l2(pair, jobs, state, locks, False) == "reused",
                f"{pair['key']}: missing verified L2 receipt")
        print(f"L2 VERIFIED ({status}): {pair['output']}", flush=True)
    print("CHECK PASSED: sub-11203 ses-02 only; 4 AFNI inputs, 4 activation L1s, "
          "2 fixed-effects L2 means (UGR and Social Doors/Doors). No subtraction, L3 or exclusions.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launch", action="store_true", help="Fit only after all four designs pass")
    args = parser.parse_args()
    os.umask(0)
    root = wave.ev.PROJECT_ROOT
    excluded = Path(os.environ.get("SOURCEDATA_EXCLUSIONS_ROOT", wave.ev.DEFAULT_EXCLUSIONS_ROOT))
    try:
        stats.setup_fsl()
        os.environ["PATH"] = wave.AFNI_BIN + ":" + os.environ["PATH"]
        with (root / "work/.afni6-stats.lock").open("a") as batch, \
                (root / "work/.wave2-intake.lock").open("a") as intake:
            for handle in (batch, intake):
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locks = (batch.fileno(), intake.fileno())
            wave.measure.LOCK_FDS = wave.smooth.LOCK_FDS = locks
            run(root, excluded, locks, args.launch)
    except Exception as exc:
        print(f"CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
