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


def afni_row(root, key):
    original = audit.input_paths(root, *key)["bold"]
    mask = original.with_name(original.name.replace("_desc-preproc_bold.", "_desc-brain_mask."))
    return dict(zip(audit.KEY, key), input_bold=str(original), input_mask=str(mask))


def preflight(root, state, key, contract, locks):
    family = "ugr" if key[2] == "ugr" else "socdoors"
    repo = root.parent / f"rf1-sra-{family}"
    require(repo.resolve() == repo, f"Redirected task checkout: {repo}")
    provenance = stats.generate(root, state, repo, key, locks)
    row = afni_row(root, key)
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


def checked_pairs(plan, runs):
    pairs = plan["pairs"]
    expected = {"ugr": [runs[2]["key"], runs[3]["key"]],
                "socialdoors": [runs[1]["key"], runs[0]["key"]]}
    require(not plan["single_ugr"] and len(pairs) == 2 and
            {p["task"]: p["input_keys"] for p in pairs} == expected, "Unexpected L2 pairing")
    return pairs


def saved_runs(root, excluded):
    """Verify the original AFNI products without smoothing or regenerating the EVs."""
    inputs = root / wave.INPUTS
    state = inputs / "sub-11203_ses-02"
    require(state.resolve() == state, "Redirected visit state")
    print(f"Local launcher present: {(root / 'code/run_11203_stats.py').is_file()}; "
          f"visit directory: {state.is_dir()}; L1 plan: {(state / 'plan.json').is_file()}; "
          f"L2 plan: {(state / 'l2-preflight/plan.json').is_file()}")
    for key in KEYS:
        name = wave.measure.label(afni_row(root, key))
        print(f"{name}: before/after receipts: " + "/".join(
            str((inputs / stage / "runs" / name / "receipt.json").is_file())
            for stage in ("before", "after")))
    path = state / "plan.json"
    require(path.is_file() and not path.is_symlink(), "No saved 11203 L1 plan; cannot verify completed fits")
    reviewed(root, excluded)
    plan = stats.read(path)
    runs, contract = plan["runs"], plan["afni"]
    require([audit.key(j) for j in runs] == KEYS, "Unexpected saved L1 keys")
    for key, job in zip(KEYS, runs):
        row = afni_row(root, key)
        name = wave.measure.label(row)
        row["input_hashes"] = wave.measure.signatures(row)
        before = wave.measure.validate_existing(inputs / "before/runs" / name, row, contract, row["input_hashes"])
        after = wave.smooth.verify_run(inputs / "after", row, contract)
        initial, achieved = (float(m["classic_fwhm_combined"]) for m in (before, after))
        image = wave.smooth.result_path(inputs / "after", row) / wave.smooth.image_name(row)
        require(job["key"] == name and job["bold"] == str(image) and job["original"] == row["input_bold"]
                and (job["before_mm"], job["after_mm"]) == (initial, achieved)
                and 0 < initial < wave.smooth.TARGET and wave.smooth.LOWER <= achieved <= wave.smooth.UPPER,
                f"{name}: AFNI input or smoothness mismatch")
        print(f"AFNI VERIFIED {name}: {initial:.3f} -> {achieved:.3f} mm")
    for job in runs:
        task, run = job["task"], job["run"]
        family, model = ("ugr", 3) if task == "ugr" else ("socdoors", 1)
        repo = root.parent / f"rf1-sra-{family}"
        folder = repo / "derivatives" / wave.VARIANT / "sub-11203/ses-02"
        output = folder / f"L1_task-{task}_ses-02_model-{model}_type-act_run-{run}_sm-0.feat"
        require(job["root"] == str(repo) and job["output"] == str(output) and output.resolve() == output
                and job["model"] == model and job["nvol"] == (240 if task == "ugr" else 218),
                f"{job['key']}: unexpected L1 plan")
    return state, runs


def check(root, excluded):
    """Read frozen plans and products only. Never call the preflight or design writers."""
    state, runs = saved_runs(root, excluded)
    jobs = {j["key"]: j for j in runs}
    for job in runs:
        require(wave.verify_ready(job), f"{job['key']}: missing L1 fit")
        print(f"L1 VERIFIED: {job['key']}")
    pairs = checked_pairs(stats.read(state / "l2-preflight/plan.json"), runs)
    for pair in pairs:
        first = jobs[pair["input_keys"][0]]
        folder = Path(first["output"]).parent
        task = pair["task"]
        output = folder / f"L2_task-{task}_ses-02_model-{first['model']}_type-act_sm-0.gfeat"
        require(pair["output"] == str(output) and pair["ncopes"] == l2.NCOPES[task]
                and stats.execute_l2(pair, jobs, state, (), False) == "reused",
                f"{task}: missing or unexpected L2 fit")
        print(f"L2 VERIFIED: {task}")
    print("CHECK PASSED: 11203 ses-02, 4 AFNI images, 4 activation L1s and 2 fixed-effects L2s. No refits.")


def resume(root, excluded, locks):
    """Fit only the outstanding jobs in the verified, visit-specific preflight."""
    state, runs = saved_runs(root, excluded)
    pending = []
    for job in runs:
        name = job["key"]
        design = state / "designs" / name / "target6.fsf"
        confounds = state / "confounds" / f"{name}_desc-FmriprepOnlyConfounds.tsv"
        require(job["rendered"] == str(design) and design.resolve() == design
                and job["confounds"] == str(confounds) and confounds.resolve() == confounds,
                f"{name}: unexpected saved design or confounds path")
        # verify_ready also checks the input signatures and FSF digest for unfitted jobs.
        if not wave.verify_ready(job):
            wave.check_design(design, job)
            pending.append(job)
    print(f"RESUME: 4 saved designs verified; {len(pending)} L1s to fit. No EV or AFNI reruns.", flush=True)
    finish(root, excluded, locks, state, runs, pending)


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
    finish(root, excluded, locks, state, runs, pending)


def finish(root, excluded, locks, state, runs, pending):
    if pending:
        wave.batch("FEAT", pending, lambda job: wave.fit(job, state, locks), 4)
    require(all(wave.verify_ready(j) for j in runs), "Not all four L1 fits verified")
    print("L1 VERIFIED: 4/4 activation runs.", flush=True)
    reviewed(root, excluded)
    plan = l2.plan(state, runs, wave.VARIANT)
    jobs = {j["key"]: j for j in runs}
    pairs = checked_pairs(plan, runs)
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--launch", action="store_true", help="Fit only after all four designs pass")
    mode.add_argument("--resume", action="store_true", help="Fit missing models from the frozen preflight only")
    mode.add_argument("--verify-only", "--check", dest="check", action="store_true",
                      help="Verify existing products without preparing or fitting")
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
            if args.check:
                check(root, excluded)
            elif args.resume:
                resume(root, excluded, locks)
            else:
                run(root, excluded, locks, args.launch)
    except Exception as exc:
        print(f"CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
