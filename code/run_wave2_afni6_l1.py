#!/usr/bin/env python3
"""December Wave 2 activation: verify all 19 target-6, base-only designs before FEAT."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import audit_task_availability as audit
import evaluate_smoothness_6mm as smooth
import measure_cohort_smoothness as measure
import prepare_wave2_evs as ev
import run_no_tedana_l1 as base


SPECS = ("11085:2", "11128:2", "11177:1", "11192:2", "11201:2")
FINISH = "work/wave2-finish-20261214-213232-927626"
EV_BATCH = "work/wave2-evs-20261214-231901-912575"
VARIANT = "fsl-wave2-no-tedana-afni6-v1"
INPUTS = "derivatives/wave2-no-tedana-afni6-v1"
EVALUATION = "derivatives/smoothness-evaluation-6mm-v1"
AFNI_BIN = "/ZPOOL/data/tools/anaconda/tug87422/envs/sharedreward-phase0/afni-bin"


def require(test, message):
    if not test:
        raise ValueError(message)


def keys(root, excluded):
    expected = ev.reviewed_keys(root, root / FINISH, SPECS, excluded)
    roster = [audit.normalize_id(r["participant_id"]) for r in ev.read_tsv(root / "bids/participants.tsv")[1]]
    require(all(roster.count(k[0]) == 1 for k in expected), "MRI roster membership changed")
    for repo in ("ugr", "socdoors"):
        rows = ev.read_tsv(root / EV_BATCH / repo / "L1-ready.tsv")[1]
        if repo == "ugr":
            for row in rows:
                row["task"] = "ugr"
        requested = {k for k in expected if (k[2] == "ugr") == (repo == "ugr")}
        require(set(audit.indexed(rows)) == requested, f"{repo}: EV manifest changed")
    require(len(expected) == 19, "Expected exactly 19 reviewed runs")
    return expected


def setup_afni(root, state):
    # Reuse only the frozen scripts, not the older cohort inventory or its outputs.
    original = root / EVALUATION
    saved = json.loads((original / "plan.json").read_text())
    tools = smooth.tools_contract()
    require(saved["tools"] == tools and saved["target_mm"] == smooth.TARGET,
            "AFNI executables or target differ from the original cohort evaluation")
    for folder in ("before/attempts", "before/runs", "after/attempts", "after/runs", "after/code"):
        (state / folder).mkdir(parents=True, exist_ok=True)
    for name in smooth.SCRIPTS:
        src = original / "code" / name
        require(measure.digest(src) == saved["wrappers"][name], f"Frozen AFNI script changed: {name}")
        targets = [state / "after/code" / name]
        if name == "measure_smoothness.sh":
            targets.append(state / "before" / name)
        for target in targets:
            if not target.exists():
                shutil.copyfile(src, target)
            require(measure.digest(target) == saved["wrappers"][name], f"Staged script differs: {target}")
    return dict(tools=tools, wrappers=saved["wrappers"],
                wrapper_sha256=saved["wrappers"]["measure_smoothness.sh"])


def smooth_input(state, row, contract, *, check_band=True):
    before, after = state / "before", state / "after"
    name = measure.label(row)
    status, reason = measure.measure(row, contract, before, 1)
    require(status != "failed", reason)
    row = dict(row, input_hashes=measure.signatures(row))
    pre = measure.validate_existing(before / "runs" / name, row, contract, row["input_hashes"])
    initial = float(pre["classic_fwhm_combined"])
    require(initial < smooth.TARGET, f"{name}: already at/above 6 mm ({initial:g}); review before launch")
    status, result = smooth.smooth_one(after, row, contract, 1)
    require(status != "failed", result)
    measured = smooth.verify_run(after, row, contract)
    achieved = float(measured["classic_fwhm_combined"])
    print(f"AFNI {name}: {initial:.3f} -> {achieved:.3f} mm ({status})", flush=True)
    require(not check_band or smooth.LOWER <= achieved <= smooth.UPPER,
            f"{name}: target review required ({achieved:g} mm); batch paused, not excluded")
    return smooth.result_path(after, row) / smooth.image_name(row), initial, achieved


def confirm_acquisition_tr(paths, smoothed, nvol, tr):
    """Require timing agreement through the final AFNI input for every task."""
    import nibabel as nib

    raw = paths["bids_bold"]
    metadata = raw.with_suffix("").with_suffix(".json")
    sidecar_tr = json.loads(metadata.read_text())["RepetitionTime"]
    require(type(sidecar_tr) in (int, float) and math.isfinite(tr) and tr > 0 and
            math.isclose(sidecar_tr, tr, abs_tol=1e-5, rel_tol=0),
            f"BIDS sidecar TR {sidecar_tr} differs from fMRIPrep TR {tr}")
    for image in (raw, paths["bold"], Path(smoothed)):
        data = nib.load(image)
        require(len(data.shape) == 4 and data.shape[3] == nvol and
                math.isclose(float(data.header.get_zooms()[3]), tr, abs_tol=1e-5),
                f"Analysis time axis mismatch: {image.name}")
    return metadata


def prepare(root, state, key, contract, *, variant=VARIANT, staged_input=None, diagnostic=False):
    sub, ses, task, run = key
    row = dict(zip(audit.KEY, key))
    name = measure.label(row)
    repo = "socdoors" if task in ("doors", "socialdoors") else task
    task_root = root.parent / f"rf1-sra-{repo}"
    model = 3 if task == "ugr" else 1
    paths = audit.input_paths(root, *key)
    original = paths["bold"]
    mask = original.with_name(original.name.replace("_desc-preproc_bold.", "_desc-brain_mask."))
    source = original.with_name(f"{name}_part-mag_desc-confounds_timeseries.tsv")
    conf = state / "confounds" / f"{name}_desc-FmriprepOnlyConfounds.tsv"
    if staged_input is None:
        frame = base.base_confounds(source)
    else:
        # Historical fMRIPrep can have fewer than six aCompCor components.
        from finish_no_tedana import base_confounds
        frame = base_confounds(source)
    base.validate_alignment(frame, original)
    if not conf.exists():
        base.atomic_write_tsv(frame, conf, preserve_existing=True)
    base.verify_existing(frame, conf)
    paths["confounds"] = conf
    states = {k: audit.file_state(p) for k, p in paths.items()}
    require(set(states.values()) == {"present"}, f"{name}: unavailable input {states}")
    nvol, tr, _, issues = audit.validate_inputs(paths, states, task)
    require(not issues, f"{name}: {issues}")
    ev_root = task_root if staged_input is None else state
    if diagnostic:
        require(task == "ugr" and staged_input is not None, "Only staged UGR designs can be probed")
        _, constants = ev.inspect_evs(ev_root, key, nvol * tr, paths["events"])
        ev_inputs = base.ev_paths(ev_root, row)
    elif task in ("trust", "sharedreward"):
        from afni6_models import additional_evs
        ev_inputs = additional_evs(ev_root, key, paths["events"])
    else:
        active = ev.validate_evs(ev_root, key, nvol * tr, paths["events"])
        ev_inputs = base.ev_paths(ev_root, row)
    if staged_input is None:
        staged = ev.validate_evs(root / EV_BATCH / repo, key, nvol * tr, paths["events"])
        require({p.name: p.read_bytes() for p in active} == {p.name: p.read_bytes() for p in staged},
                f"{name}: EVs differ from verified batch")
        row.update(input_bold=str(original), input_mask=str(mask))
        bold, initial, achieved = smooth_input(state, row, contract)
    else:
        bold, initial, achieved = staged_input
    base.validate_alignment(frame, bold)
    output = task_root / f"derivatives/{variant}/sub-{sub}/ses-{ses}/L1_task-{task}_ses-{ses}_model-{model}_type-act_run-{run}_sm-0.feat"
    require(output.resolve() == output, f"Unexpected output symlink: {output}")
    scripts = [task_root / "code/L1stats.sh", task_root / "code/project_config.sh",
               task_root / "code/l1_timing.py",
               task_root / f"templates/L1_task-{task}_model-{model}_type-act.fsf"]
    inputs = [*paths.values(), source, mask, bold, bold.parent / "receipt.json",
              *ev_inputs, *scripts]
    inputs.append(confirm_acquisition_tr(paths, bold, nvol, tr))
    print(f"{name}: BIDS JSON, raw, preprocessed and AFNI images agree: TR={tr:.6f} s, n={nvol}")
    job = dict(zip(audit.KEY, key)) | dict(
        key=name, root=str(task_root), project_root=str(root), output=str(output),
        bold=str(bold), original=str(original),
        confounds=str(conf), columns=list(frame), tr=tr, nvol=nvol, model=model,
        inputs=[base.signature(p) for p in inputs], before_mm=initial, after_mm=achieved,
        rendered=str(state / "designs" / name / "target6.fsf"))
    if staged_input is not None:
        job["ev_root"] = str(ev_root / "derivatives/fsl/EVfiles")
        job["events"] = str(paths["events"])
    if diagnostic:
        job["diagnostic_only"] = True
        job["constant_modulators"] = constants
    return job


def check_design(fsf, job):
    base.validate_fsf(fsf, job)
    text = fsf.read_text()
    for field, expected in (("smooth", 0), ("ndelete", 0), ("confoundevs", 1),
                            ("motionevs", 0)):
        values = re.findall(r'^set fmri\(' + field + r'\)\s+"?([0-9.]+)"?\s*$', text, re.M)
        require(len(values) == 1 and math.isclose(float(values[0]), expected, abs_tol=1e-5),
                f"{job['key']}: unexpected {field}: {values}, expected {expected}")
    if job["task"] in ("trust", "sharedreward"):
        from afni6_models import additional_design
        return additional_design(fsf, job)
    diag = base.validate_design(fsf.with_suffix(".mat"), fsf.with_suffix(".con"), job)
    required = (11 if job["task"] == "ugr" else 4) + len(job["columns"])
    require(diag["design_columns"] == required, "Unexpected FEAT task/nuisance column count")
    return diag


def compile_design(job, log, lock_fds):
    # The task renderers know the EV layouts. Only their activation FSFs are
    # used, never their default 5-mm FEAT launch or legacy output locations.
    fsf = Path(job["rendered"])
    fsf.parent.mkdir(parents=True, exist_ok=True)
    repo = Path(job["root"])
    scratch = fsf.parent / "render"
    sub, ses, task, run = audit.key(job)
    if task in ("trust", "sharedreward"):
        # These two wrappers derive the EV path from the derivative root.
        scratch = Path(job["ev_root"]).parent
    upstream = Path(job["project_root"])
    env = dict(os.environ, RF1_SRA_UPSTREAM_ROOT=str(upstream), BIDS_ROOT=str(upstream / "bids"),
               RF1_SRA_ALLOW_EXTERNAL_FSL_DERIVATIVES_ROOT="1", TARGET_FWHM_MM="6",
               FSL_DERIVATIVES_ROOT=str(scratch),
               EV_FILES_ROOT=job.get("ev_root", str(repo / "derivatives/fsl/EVfiles")))
    cmd = ["bash", "code/L1stats.sh", sub, run, "0"]
    if task in ("socialdoors", "doors"):
        cmd.append(task)
    direct = task == "sharedreward"
    source = job["bold"] if direct else job["original"]
    cmd += ["--session", ses, "--bold", source, "--confounds", job["confounds"], "--render-only"]
    subprocess.run(cmd, cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT,
                   check=True, pass_fds=lock_fds)
    folder = scratch / f"sub-{sub}/ses-{ses}"
    original, = folder.glob(f"L1_*_run-{run}.fsf")
    text = original.read_text()
    dest = Path(job["output"]).with_suffix("")
    old = folder / dest.name.replace("_sm-0", "_smTo-6" if direct else "_sm-5")
    for old_line, replacement in [
        (f'set fmri(smooth) {0 if direct else 5}', 'set fmri(smooth) 0'),
        (f'set fmri(outputdir) "{old}"', f'set fmri(outputdir) "{dest}"'),
        (f'set feat_files(1) "{source}"', f'set feat_files(1) "{job["bold"]}"'),
    ]:
        require(text.splitlines().count(old_line) == 1, f"Unexpected task template: {old_line}")
        text = text.replace(old_line, replacement)
    fsf.write_text(text)
    base.validate_fsf(fsf, job)
    subprocess.run(["feat_model", str(fsf.with_suffix("")), job["confounds"]],
                   cwd=fsf.parent, stdout=log, stderr=subprocess.STDOUT, check=True, pass_fds=lock_fds)
    return fsf


def render(job, log, lock_fds):
    require(not job.get("diagnostic_only"), "Diagnostic design is not a fit")
    return check_design(compile_design(job, log, lock_fds), job)


def verify_ready(job, *, snapshot=None):
    require(not job.get("diagnostic_only"), "Diagnostic design is not a fit")
    if snapshot is None:
        base.verify_signatures(job["inputs"])
    else:
        snapshot.verify_inputs(job)
    require(measure.digest(Path(job["rendered"])) == job["fsf_sha256"],
            f"{job['key']}: preflighted design changed")
    output = Path(job["output"])
    require(not list(output.parent.glob(output.stem + "+*.feat")), f"Alternate FEAT directory: {output}")
    if os.path.lexists(output):
        require(base.completion(job).is_file(), f"Unverified FEAT directory preserved: {output}")
        if job.get("task") in ("trust", "sharedreward"):
            from afni6_models import additional_outputs
            saved = json.loads(base.completion(job).read_text())
            require(saved["job"] == job, "Existing variant belongs to different inputs")
            base.verify_signatures(saved["outputs"])
            additional_outputs(job)
        else:
            base.verified_complete(job)
        # Keep the original job for exact receipt equality; only the phase
        # validator's code lookup can come from a verified historical snapshot.
        design = job if snapshot is None else dict(job, root=str(snapshot.root))
        check_design(output / "design.fsf", design)
        return True
    return False


def preflight(root, state, key, contract, lock_fds):
    job = prepare(root, state, key, contract)
    return preflight_job(job, state, lock_fds)


def preflight_job(job, state, lock_fds):
    output = Path(job["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    require(os.access(output.parent, os.W_OK | os.X_OK), f"Cannot write to {output.parent}")
    fsf = Path(job["rendered"])
    if os.path.lexists(output):
        require(base.completion(job).is_file(), f"Unverified FEAT directory preserved: {output}")
        diag = check_design(fsf, job)
    else:
        log_path = state / "logs" / (job["key"] + ".preflight.log")
        with log_path.open("a") as log:
            diag = render(job, log, lock_fds)
    job["fsf_sha256"] = measure.digest(fsf)
    complete = verify_ready(job)
    print(f"READY {job['key']}: base columns={len(job['columns'])}, "
          f"residual df (unwhitened)={diag['residual_dof_unwhitened']}, complete={complete}", flush=True)
    return job


def fit(job, state, lock_fds):
    if verify_ready(job):
        print(f"REUSED {job['key']}: verified complete", flush=True)
        return
    print(f"FITTING {job['key']}", flush=True)
    output = Path(job["output"])
    with (state / "logs" / (job["key"] + ".feat.log")).open("a") as log:
        subprocess.run(["feat", job["rendered"]], cwd=Path(job["rendered"]).parent,
                       stdout=log, stderr=subprocess.STDOUT, check=True, pass_fds=lock_fds)
    base.verify_signatures(job["inputs"])
    if job["task"] in ("trust", "sharedreward"):
        from afni6_models import additional_outputs
        additional_outputs(job, check_maps=True)
    else:
        base.validate_output(job)
    diag = check_design(output / "design.fsf", job)
    # As in both task workers, the input is already in MNI space.
    reg = output / "reg"
    reg.mkdir(exist_ok=True)
    identity = Path(os.environ["FSLDIR"]) / "etc/flirtsch/ident.mat"
    for name, source in (("example_func2standard.mat", identity), ("standard2example_func.mat", identity),
                         ("standard.nii.gz", output / "mean_func.nii.gz")):
        link = reg / name
        if not os.path.lexists(link):
            link.symlink_to(source)
        require(link.is_file() and link.samefile(source), f"Unexpected registration link: {link}")
    products = [p for p in output.rglob("*") if p.is_file() and
                (p.suffix in {".fsf", ".mat", ".con"} or p.name.endswith(".nii.gz"))]
    base.write_json(base.completion(job), {"job": job, "outputs": [base.signature(p) for p in sorted(products)],
                                           **diag})
    print(f"COMPLETED {job['key']}", flush=True)


def batch(stage, items, worker, jobs):
    failures, results = 0, []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        pending = {pool.submit(worker, item): item for item in items}
        for future in as_completed(pending):
            try:
                results.append(future.result())
            except Exception as exc:
                item = pending[future]
                name = item["key"] if isinstance(item, dict) else " ".join(item)
                print(f"{stage} FAILED {name}: {exc}", flush=True)
                failures += 1
    require(not failures, f"{stage}: {failures}/{len(items)} failed; "
            + ("no FEAT fits launched" if stage == "PREFLIGHT" else "completed fits preserved"))
    return results


def run(root, excluded, args, lock_fds):
    expected = keys(root, excluded)
    state = root / INPUTS
    require(state.resolve() == state, "Refusing redirected working directory")
    (state / "logs").mkdir(parents=True, exist_ok=True)
    print(f"Isolated inputs and per-run logs: {state}", flush=True)
    prior_afni = list((state / "after/runs").glob("*/receipt.json"))
    prior_fits = []
    for repo in ("ugr", "socdoors"):
        folder = root.parent / f"rf1-sra-{repo}/derivatives/{VARIANT}"
        prior_fits.extend(folder.glob("sub-*/ses-02/*.feat/no_tedana_success.json"))
    print(f"Prior artifacts (not yet verified): {len(prior_afni)} AFNI and {len(prior_fits)} L1 receipts",
          flush=True)
    contract = setup_afni(root, state)
    # Do not enqueue a single fit until ALL designs have passed and the reviewed
    # roster, decision files, inputs and completed outputs have been rechecked.
    runs = batch("PREFLIGHT", expected, lambda key: preflight(root, state, key, contract, lock_fds), args.jobs)
    runs.sort(key=audit.key)
    require([audit.key(job) for job in runs] == expected == keys(root, excluded), "Run identities changed")
    complete = sum(verify_ready(job) for job in runs)
    base.write_json(state / "plan.json", {"runs": runs, "afni": contract})
    print(f"PREFLIGHT PASSED: {len(runs)}/19; {complete} complete; no TEDANA, AFNI target 6 mm, "
          "FEAT smoothing 0 mm", flush=True)
    if not args.launch:
        print("Preflight only. No FEAT fits launched.")
        return
    batch("FEAT", runs, lambda job: fit(job, state, lock_fds), args.jobs)
    for job in runs:
        require(verify_ready(job), f"Missing FEAT result: {job['key']}")
    print("CHECK PASSED: 19/19 activation L1 outputs verified (9 UGR, 5 Social Doors, 5 Doors). "
          "No QC exclusions or L2/L3 changes.")
    if args.prepare_l2:
        from prepare_afni6_l2 import stage
        stage(state, runs, VARIANT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=10)
    parser.add_argument("--launch", action="store_true", help="Fit activation only after all 19 preflights pass")
    parser.add_argument("--prepare-l2", action="store_true", help="Stage fixed-effects designs after verified L1; no L2 fits")
    args = parser.parse_args()
    if args.prepare_l2 and not args.launch:
        parser.error("--prepare-l2 requires --launch")
    if not 1 <= args.jobs <= 19:
        parser.error("--jobs must be 1 to 19")
    os.umask(0)
    os.environ.update(base.THREAD_ENV, FSLSUB_PARALLEL="1", FSLOUTPUTTYPE="NIFTI_GZ")
    root = ev.PROJECT_ROOT
    excluded = Path(os.environ.get("SOURCEDATA_EXCLUSIONS_ROOT", ev.DEFAULT_EXCLUSIONS_ROOT))
    try:
        fsl = Path(os.environ.get("FSLDIR") or "/usr/local/fsl")
        os.environ["FSLDIR"] = str(fsl)
        os.environ["PATH"] = f"{AFNI_BIN}:{fsl}/share/fsl/bin:{Path(sys.executable).parent}:{fsl}/bin:" + os.environ["PATH"]
        require((fsl / "etc/flirtsch/ident.mat").is_file(), "Check FSLDIR: missing ident.mat")
        for name in ("fslnvols", "feat_model", "feat", "film_gls"):
            require(shutil.which(name), f"Missing FSL command: {name}")
        with (root / "work/.wave2-intake.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            measure.LOCK_FDS = smooth.LOCK_FDS = (lock.fileno(),)
            run(root, excluded, args, (lock.fileno(),))
    except Exception as exc:
        print(f"CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
