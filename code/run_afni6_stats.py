#!/usr/bin/env python3
"""Run the reviewed December L2s or an isolated historical activation family."""
import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import audit_task_availability as audit
import build_afni6_inputs as cohort
import finish_no_tedana as finish
import measure_cohort_smoothness as measure
import prepare_afni6_l2 as l2
import run_no_tedana_l1 as base
import run_wave2_afni6_l1 as wave
from run_wave2_afni6_l1 import require


VARIANT = "fsl-no-tedana-afni6-v1"
STATE = "derivatives/afni6-stats-v1"
TASKS = {"ugr": {"ugr"}, "socdoors": {"socialdoors", "doors"}, "trust": {"trust"},
         "sharedreward": {"sharedreward"}}
SR_LIST = "logs/records/phase-resolved-20261005-144746/L1-all.tsv"
SR_SHA = "03f9847f21bbae829c328c396d80e709a687e9a7abb955fcf34ed48a79ee5d1e"
# See docs/behavior-source-repairs.md. Never infer a replacement from a neighbor.
SOURCE_HOLDS = {
    ("10590", "02", "doors", "1"), ("10716", "02", "ugr", "1"),
    ("10486", "01", "trust", "2"), ("10617", "01", "trust", "2"),
    ("10974", "01", "trust", "2"), ("11450", "01", "trust", "1"),
    ("12037", "01", "trust", "2"),
}
# All decisions missed; see docs/no-tedana-unselected-reconciliation.md.
MODEL_HOLDS = {("11125", "01", task, "1") for task in TASKS["socdoors"]}


def read(path):
    return json.loads(path.read_text())


def registry(root, excluded):
    rows = audit.indexed(measure.read_tsv(root / cohort.REGISTRY / "inputs.tsv"))
    old = {k for k, r in cohort.historical(root)[2].items() if r["evaluation_action"] == "smooth"}
    new = cohort.december_keys(root)
    require(len(old) == 2786 and len(rows) == 2805 and set(rows) == old | new,
            "Expected the verified 2,786 historical + 19 December AFNI registry")
    require(excluded.is_dir(), "Missing source-exclusion directory")
    blocked = {m[1] for p in excluded.iterdir() if p.is_dir()
               and (m := re.match(r"Smith-SRA-(\d+)(?:-|$)", p.name, re.I))}
    for k, r in rows.items():
        require(k[0] not in blocked and r["source"] == ("wave2" if k in new else "historical")
                and float(r["afni_target_mm"]) == 6 and float(r["feat_smoothing_mm"]) == 0,
                f"Source exclusion or AFNI contract changed: {k}")
    return rows


def reward_list(repo):
    path = repo / SR_LIST
    require(measure.digest(path) == SR_SHA, "Expected reviewed phase-resolved Shared Reward manifest")
    keys = audit.indexed(dict(row, task="sharedreward") for row in measure.read_tsv(path))
    require(len(keys) == 655 and ("10657", "01", "sharedreward", "1") not in keys
            and ("10657", "01", "sharedreward", "2") in keys, "Shared Reward authorization changed")
    return set(keys)


def trust_list(root):
    rows = measure.read_tsv(root / "qc/trust_analysis/run_eligibility.tsv")
    ready = audit.indexed(dict(r, subject=r["participant_id"], task="trust") for r in rows
                          if r["structural_status"] == "pass" and r["source_excluded"] == "false")
    require(len(ready) == 647, "Trust structural handoff changed")
    return set(ready)


def select(root, family, rows):
    candidates = {k for k, r in rows.items() if k[2] in TASKS[family] and r["source"] == "historical"}
    roster = Counter(audit.normalize_id(r["participant_id"]) for r in measure.read_tsv(root / "bids/participants.tsv"))
    manual = audit.indexed(measure.read_tsv(root / "code/task_availability_holds.tsv"))
    path = root / "qc/run_disposition.tsv"
    decisions = audit.indexed(measure.read_tsv(path)) if path.exists() else {}
    allowed = reward_list(root.parent / "rf1-sra-sharedreward") if family == "sharedreward" else candidates
    if family == "trust":
        require(candidates - SOURCE_HOLDS == trust_list(root), "Trust inventory differs from approved keys")
    require(allowed and allowed <= candidates, "No runs or missing approved keys")
    held = {}
    for key in sorted(candidates):
        require(roster[key[0]] == 1, f"Missing or duplicate BIDS participant: {key}")
        if key in MODEL_HOLDS or key in manual or (key in decisions and decisions[key]["decision"] != "include"):
            held[key] = "existing hold/disposition"
        elif key in SOURCE_HOLDS:
            held[key] = "unavailable or unresolved behavioral source"
        elif key not in allowed:
            held[key] = "outside reviewed phase-resolved activation list"
    return sorted(candidates - held.keys()), held


def afni_input(root, row):
    key = audit.key(row)
    raw = audit.input_paths(root, *key)["bold"]
    mask = raw.with_name(raw.name.replace("_desc-preproc_bold.", "_desc-brain_mask."))
    directory = root / wave.EVALUATION if row["source"] == "historical" else root / wave.INPUTS / "after"
    image = wave.smooth.result_path(directory, row) / wave.smooth.image_name(row)
    require((str(raw), str(mask), str(image)) == (row["original"], row["mask"], row["bold"])
            and image.resolve() == image, f"Unexpected AFNI paths: {key}")
    receipt = read(image.parent / "receipt.json")
    require(receipt["target_mm"] == 6 and row["sha256"] == receipt["output_sha256"] == measure.digest(image)
            and receipt["input_hashes"] == measure.signatures(dict(input_bold=raw, input_mask=mask)),
            f"AFNI/source hash mismatch: {key}")
    return image, float(row["before_mm"]), float(row["after_mm"])


def generate(root, state, repo, key, lock_fds):
    sub, ses, task, run = key
    events = audit.input_paths(root, *key)["events"]
    name = measure.label(dict(zip(audit.KEY, key)))
    code = repo / "code"
    scripts = [code / "gen_model3_evs.py"] if task == "ugr" else [
        code / "gen3colfiles.sh", code / "BIDSto3col.sh", code / "project_config.sh"]
    if task == "sharedreward":
        scripts += [code / "phase_resolved_activation.py", repo / SR_LIST]
    require(all(p.is_file() for p in [events, *scripts]), f"{name}: missing events or task code in {repo}")
    provenance = [base.signature(p) for p in [events, *scripts]]
    with tempfile.TemporaryDirectory(dir=state) as temp:
        fsl = Path(temp) / "derivatives/fsl"
        directory = fsl / f"EVfiles/sub-{sub}/ses-{ses}/{task}"
        env = dict(os.environ, RF1_SRA_UPSTREAM_ROOT=str(root), BIDS_ROOT=str(root / "bids"),
                   RF1_SRA_ALLOW_EXTERNAL_FSL_DERIVATIVES_ROOT="1", FSL_DERIVATIVES_ROOT=str(fsl),
                   EV_FILES_ROOT=str(fsl / "EVfiles"))
        if task == "ugr":
            directory /= "model-3"
            cmd = [sys.executable, scripts[0], "--events", events, "--output-dir", directory, "--run", run]
        else:
            cmd = ["bash", scripts[0], "--subject", sub, "--session", ses, "--run", run]
            if task in TASKS["socdoors"]:
                cmd.extend(["--task", task])
        with (state / "logs" / f"{name}.ev.log").open("a") as log:
            subprocess.run(cmd, env=env, cwd=repo, stdout=log, stderr=subprocess.STDOUT,
                           pass_fds=lock_fds, check=True)
        dest = state / directory.relative_to(temp)
        files = {dest / p.name: p for p in directory.glob(f"run-{run}_*.txt")}
        require(files and dest.resolve() == dest and not set(dest.glob(f"run-{run}_*.txt")) - files.keys(),
                f"Missing or stale EV set: {name}")
        base.verify_signatures(provenance)
        wave.ev.install(files)
    return provenance


def historical_l1(root, state, family, row, lock_fds, launch):
    key = audit.key(row)
    staged = afni_input(root, row)
    provenance = generate(root, state, root.parent / f"rf1-sra-{family}", key, lock_fds)
    job = wave.prepare(root, state, key, None, variant=VARIANT, staged_input=staged)
    job["inputs"].extend(provenance)
    wave.preflight_job(job, state, lock_fds)
    if launch:
        wave.fit(job, state, lock_fds)
        require(wave.verify_ready(job), "No verified L1 receipt after FEAT")
    return job


def dependencies(pair, jobs):
    result = []
    for key, path in zip(pair["input_keys"], pair["inputs"], strict=True):
        job = jobs[key]
        folder = Path(path)
        require(path == job["output"] and wave.verify_ready(job), f"Unverified L1: {key}")
        dof = float((folder / "stats/dof").read_text().strip())
        require(0 < dof <= job["nvol"], f"Bad L1 DOF: {key}")
        result.extend([base.signature(folder / "stats/dof"), base.signature(base.completion(job))])
        identity = Path(os.environ["FSLDIR"]) / "etc/flirtsch/ident.mat"
        for label, target in (("example_func2standard.mat", identity), ("standard2example_func.mat", identity),
                              ("standard.nii.gz", folder / "mean_func.nii.gz")):
            link = folder / "reg" / label
            require(link.samefile(target), f"Registration link changed: {link}")
            result.append(base.signature(link))
    return result


def execute_l2(pair, jobs, state, lock_fds, launch):
    base.verify_signatures(pair["code"])
    fsf = Path(pair["rendered"])
    finish.validate_l2_fsf(fsf, pair)
    deps = dependencies(pair, jobs)
    out = Path(pair["output"])
    receipt = out / "no_tedana_l2_success.json"
    require(out.resolve() == out and not list(out.parent.glob(out.stem + "+*.gfeat")),
            f"Redirected or competing L2 directory: {out}")
    if os.path.lexists(out):
        require(receipt.is_file(), f"Partial or unverified L2 preserved: {out}")
        saved = read(receipt)
        require(saved["job"] == pair and saved["dependencies"] == deps, "Changed L2 plan or dependencies")
        base.verify_signatures(saved["outputs"])
        finish.validate_l2(pair)
        return "reused"
    if not launch:
        return "ready"
    print(f"FITTING {pair['key']}", flush=True)
    with (state / "logs" / (pair["key"] + ".feat.log")).open("a") as log:
        subprocess.run(["feat", fsf], cwd=fsf.parent, stdout=log, stderr=subprocess.STDOUT,
                       pass_fds=lock_fds, check=True)
    finish.validate_l2(pair)
    if pair["task"] == "sharedreward":
        import nibabel as nib
        from afni6_models import shared
        first = jobs[pair["input_keys"][0]]
        sr, contrasts = shared(first["root"])
        sr.check_l2(out, list(map(Path, pair["inputs"])), contrasts, nib.load(first["bold"]))
    base.verify_signatures(pair["code"])
    require(dependencies(pair, jobs) == deps, "L1 inputs changed during L2")
    base.write_json(receipt, dict(job=pair, dependencies=deps,
                                 outputs=[base.signature(p) for p in finish.l2_products(pair)]))
    print(f"COMPLETED {pair['key']}", flush=True)
    return "completed"


def december(root, state, rows, excluded, lock_fds):
    runs = read(state / "plan.json")["runs"]
    require([audit.key(j) for j in runs] == wave.keys(root, excluded), "December L1 keys changed")
    for job in runs:
        image, _, _ = afni_input(root, rows[audit.key(job)])
        repo = "ugr" if job["task"] == "ugr" else "socdoors"
        require(Path(job["root"]) == root.parent / f"rf1-sra-{repo}" and str(image) == job["bold"]
                and wave.verify_ready(job), "Unverified December fit")
    frozen = read(state / "l2-preflight/plan.json")
    plan = l2.plan(state, runs, wave.VARIANT)
    require(plan == frozen and Counter(p["task"] for p in plan["pairs"]) == {"ugr": 4, "socialdoors": 5}
            and [s["key"] for s in plan["single_ugr"]] == ["sub-11177_ses-02_task-ugr_run-1"],
            "Frozen December L2 designs or pairings changed")
    jobs = {j["key"]: j for j in runs}
    for pair in plan["pairs"]:
        execute_l2(pair, jobs, state, lock_fds, False)
    print("19 December L1s verified; 4 UGR and 5 Social Doors/Doors means; 11177 UGR stays L1.")
    return jobs, plan


def isolate(repo):
    folder = repo / "derivatives" / VARIANT
    require((repo / "code/L1stats.sh").is_file() and folder.resolve() == folder,
            f"Missing repository or redirected output: {repo}")
    folder.mkdir(parents=True, exist_ok=True)
    # Trust's checkout ignores derivatives/fsl but not sibling variants.
    ignore = folder / ".gitignore"
    if not os.path.lexists(ignore):
        with ignore.open("x") as f:
            f.write("*\n")
    require(not ignore.is_symlink() and ignore.read_text() == "*\n", "Unexpected derivative ignore file")


def freeze_task(repo, family, state):
    """Keep one task code version across a long batch, including later resumes."""
    scripts = ["L1stats.sh", "project_config.sh"]
    scripts += ["gen_model3_evs.py"] if family == "ugr" else ["BIDSto3col.sh", "gen3colfiles.sh"]
    if family == "sharedreward":
        scripts.append("phase_resolved_activation.py")
    paths = [repo / "code" / script for script in scripts]
    model = 3 if family == "ugr" else 1
    for task in sorted(TASKS[family]):
        for level in (["L1"] if task == "doors" else ["L1", "L2"]):
            paths.append(repo / f"templates/{level}_task-{task}_model-{model}_type-act.fsf")
    for p in paths:
        require(p.is_file(), f"Required task file missing: {p}")
    records = [base.signature(p) for p in paths]
    manifest = state / "task-code.json"
    if not manifest.exists():
        base.write_json(manifest, records)
    require(read(manifest) == records, "Historical task code changed; do not mix fits")
    return records


def history(root, state, rows, args, lock_fds):
    family = args.family
    keys, held = select(root, family, rows)
    repo = root.parent / f"rf1-sra-{family}"
    isolate(repo)
    code = freeze_task(repo, family, state)
    print(f"{family}: {len(keys)} candidates, {len(held)} prior holds/outside manifest; no age or QC filter.")
    for key, reason in held.items():
        print("HELD", *key, reason)
    # A technical failure is not a new exclusion. Keep it visible and never
    # promote the surviving half of a failed pair as a single-run result.
    def attempt(key):
        try:
            base.verify_signatures(code)
            job = historical_l1(root, state, family, rows[key], lock_fds, args.launch)
            return key, job
        except Exception as exc:
            print("L1 FAILED", *key, str(exc), flush=True)
            return key, None

    outcomes = dict(wave.batch("L1", keys, attempt, args.jobs))
    base.verify_signatures(code)
    require((keys, held) == select(root, family, rows), "Selection changed during L1")
    failed = {key for key in keys if outcomes[key] is None}
    jobs = {outcomes[k]["key"]: outcomes[k] for k in keys if k not in failed}
    base.write_json(state / "l1-status.json", dict(launched=args.launch, failed=sorted(failed),
                    held=[list(k) + [v] for k, v in held.items()], runs=list(jobs.values())))
    print(f"L1 {'verified' if args.launch else 'preflighted'} {len(jobs)}/{len(keys)}; failures: {len(failed)}")
    require(args.launch or not failed, "L1 preflight failed")
    if not args.launch:
        return jobs, None, failed
    blocked = {k[:2] for k in failed}
    usable = [j for j in jobs.values() if audit.key(j)[:2] not in blocked]
    plan = l2.plan(state, usable, VARIANT, allow_incomplete=True)
    base.verify_signatures(code)
    base.write_json(state / "l2-preflight/plan.json", plan)
    print(f"{len(plan['pairs'])} complete pairs; {len(plan['unpaired_l1'])} unpaired L1s; "
          f"{len(blocked)} visits with technical failures held from L2.")
    return jobs, plan, failed


def run(root, args, lock_fds):
    excluded = Path(os.environ.get("SOURCEDATA_EXCLUSIONS_ROOT", wave.ev.DEFAULT_EXCLUSIONS_ROOT))
    rows = registry(root, excluded)
    is_new = args.family == "wave2"
    state = root / wave.INPUTS if is_new else root / STATE / args.family
    require(state.resolve() == state, "Refusing redirected state root")
    (state / "logs").mkdir(parents=True, exist_ok=True)
    print(f"State and individual logs: {state}; L1 jobs={args.jobs}, L2 jobs={args.l2_jobs}")
    print(f"Free space: {shutil.disk_usage(state).free / 2**40:.2f} TiB")
    if is_new:
        jobs, plan = december(root, state, rows, excluded, lock_fds)
        failed = set()
    else:
        jobs, plan, failed = history(root, state, rows, args, lock_fds)
    if not args.launch:
        print("PREFLIGHT ONLY: no fits launched.")
        return
    results = wave.batch("L2", plan["pairs"], lambda p: execute_l2(p, jobs, state, lock_fds, True), args.l2_jobs)
    require(registry(root, excluded) == rows, "Registry changed during execution")
    print(f"L2 verified: {len(results)} {dict(Counter(results))}; fixed-effects means, no subtraction.")
    require(not failed, f"{len(failed)} L1 failures; verified unaffected outputs preserved")
    print(f"CHECK PASSED: {args.family} activation L1={len(jobs)}, L2={len(results)}; "
          "AFNI target 6, FEAT smoothing 0, no TEDANA regressors. No L3 or exclusion changes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family", choices=["wave2", *TASKS])
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--jobs", type=int, default=16)
    parser.add_argument("--l2-jobs", type=int, default=3)
    parser.add_argument("--launch", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.jobs <= 32 or not 1 <= args.l2_jobs <= 8:
        parser.error("Require 1..32 L1 workers and 1..8 L2 workers")
    os.umask(0)
    root = args.project.resolve()
    fsl = Path(os.environ.get("FSLDIR") or "/usr/local/fsl")
    os.environ.update(base.THREAD_ENV, FSLSUB_PARALLEL="1", FSLOUTPUTTYPE="NIFTI_GZ",
                      FSLDIR=str(fsl), RF1_INCLUDE_SOURCE_EXCLUDED="0")
    os.environ["PATH"] = f"{fsl}/share/fsl/bin:{Path(sys.executable).parent}:{fsl}/bin:" + os.environ["PATH"]
    try:
        require((fsl / "etc/flirtsch/ident.mat").is_file(), "FSL identity matrix unavailable")
        for name in ("fslnvols", "fslval", "feat_model", "feat", "film_gls"):
            require(shutil.which(name), f"Missing FSL tool: {name}")
        with (root / "work/.wave2-intake.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run(root, args, (lock.fileno(),))
    except Exception as exc:
        print(f"CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
