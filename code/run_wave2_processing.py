#!/usr/bin/env python3
"""Process verified Wave 2 visits through fMRIPrep or finish their L1 inputs."""
import argparse
import csv
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import nibabel as nib

from check_wave2_stage import check_images
from make_repair_runlists import DEFAULT_EXCLUSIONS_ROOT, PROJECT_ROOT
from participants import exclusions
from pipeline_utils import tedana_expected_outputs


def preflight(root, intake, specs, excluded_root):
    intake = intake.resolve()
    if intake.parent != (root / "work").resolve() or not intake.is_dir():
        raise ValueError("Expected an existing intake directory directly under work/")
    expected = {}
    for spec in specs:
        if not re.fullmatch(r"[0-9]{5}:[12]", spec) or spec[:5] in expected:
            raise ValueError("Use unique SUBJECT:UGR_RUNS pairs (:1 or :2)")
        expected[spec[:5]] = int(spec[-1])
    passed = (intake / "bids-passed.txt").read_text().splitlines()
    if not passed or sorted(passed) != sorted(expected):
        raise ValueError("Requested visits do not exactly match bids-passed.txt")
    report = json.loads((intake / "inventory.json").read_text())
    candidates = {r["subject"] for r in report["sessions"]
                  if r["session"] == "02" and r["status"] == "new_session_candidate"}
    excluded = exclusions(excluded_root)
    runs = {}
    for sub in sorted(passed):
        if sub not in candidates or f"sub-{sub}" in excluded:
            raise ValueError("Visit not eligible under inventory or current source exclusions")
        check_images(root, sub, expected[sub])
        func = root / "bids" / f"sub-{sub}/ses-02/func"
        runs[sub] = sorted(p.name.removesuffix("_echo-1_part-mag_bold.nii.gz")
                           for p in func.glob("*_echo-1_part-mag_bold.nii.gz"))
        for stem in runs[sub]:
            if not (func / f"{stem}_events.tsv").stat().st_size:
                raise ValueError(f"{stem}: empty events file")
        print(f"Verified sub-{sub} ses-02: {len(runs[sub])} runs")
    return runs


def plan_batch(root, intake, specs, also, excluded_root):
    runs = preflight(root, intake, specs, excluded_root)
    if also:
        directory, spec = also
        extra = preflight(root, Path(directory), [spec], excluded_root)
        if runs.keys() & extra.keys():
            raise ValueError("Duplicate visit across intakes")
        runs.update(extra)
    print(f"Planned ses-02: {len(runs)} visits, {sum(map(len, runs.values()))} runs")
    return runs


def iqm(root, sub, stem):
    return root / "derivatives/mriqc" / f"sub-{sub}/ses-02/func/{stem}_echo-2_part-mag_bold.json"


def verify_products(root, runs):
    for sub, stems in runs.items():
        rel = Path(f"sub-{sub}/ses-02/func")
        func = root / "derivatives/fmriprep" / rel
        for stem in stems:
            if not json.loads(iqm(root, sub, stem).read_text()):
                raise ValueError(f"{stem}: empty MRIQC output")
            shape = nib.load(root / "bids" / rel / f"{stem}_echo-1_part-mag_bold.nii.gz").shape
            echoes = [nib.load(func / f"{stem}_echo-{e}_part-mag_desc-preproc_bold.nii.gz").shape
                      for e in range(1, 5)]
            mni = nib.load(func / f"{stem}_part-mag_space-MNI152NLin6Asym_desc-preproc_bold.nii.gz")
            with (func / f"{stem}_part-mag_desc-confounds_timeseries.tsv").open() as f:
                rows = sum(1 for line in f if line.strip()) - 1
            if (len(shape) != 4 or len(set(echoes)) != 1 or rows != shape[3]
                    or echoes[0][3:] != (rows,) or mni.shape[3:] != (rows,)):
                raise ValueError(f"{stem}: inconsistent echo, MNI or confound dimensions")
    print(f"CHECK PASSED: {len(runs)} ses-02 visits, {sum(map(len, runs.values()))} runs; "
          "MRIQC, four fMRIPrep echoes, MNI BOLD and confound counts verified.")


def run_stage(root, *cmd):
    print("STAGE:", *cmd, flush=True)
    subprocess.run(cmd, cwd=root, check=True, stdin=subprocess.DEVNULL)


def process(root, out, runs, excluded_root):
    def run(*cmd):
        run_stage(root, *cmd)

    subjects = out / "subjects.txt"
    subjects.write_text("".join(f"{sub}\n" for sub in sorted(runs)))
    batch = ["--sublist", subjects]
    run("bash", "code/check_bids.sh", *batch)
    run("bash", "code/run_warpkit.sh", *batch, "--session", "02", "--jobs", "4")
    run("bash", "code/check_warpkit.sh", *batch)
    run(sys.executable, "code/addIntendedFor.py", *batch, "--session", "02")
    run(sys.executable, "code/make_repair_runlists.py", *batch, "--outdir", out,
        "--prefix", "wave2", "--exclusions-root", excluded_root,
        "--source-root", os.environ.get("SOURCEDATA_ROOT", "/ZPOOL/data/sourcedata/sourcedata/rf1-sra"))
    if (out / "wave2_fmriprep-ready.txt").read_text().splitlines() != sorted(runs):
        raise ValueError(f"Prerequisite mismatch; inspect {out}/wave2_missing-paths.tsv")
    for sub, stems in runs.items():
        if all(iqm(root, sub, stem).is_file() for stem in stems):
            print(f"SKIP sub-{sub} ses-02: all MRIQC JSON files present")
        else:
            run("bash", "code/mriqc.sh", sub, "02")
    run("bash", "code/check_mriqc.sh", *batch)
    run("bash", "code/run_fmriprep.sh", *batch, "--wave2-func", "--jobs", "2")
    run("bash", "code/check_fmriprep.sh", *batch)
    verify_products(root, runs)


def check_resume_state(root, runs):
    """Refuse partial or out-of-scope inputs before launching any TEDANA worker."""
    derivatives = root / "derivatives"
    present = 0
    for sub, stems in runs.items():
        directory = derivatives / "tedana" / f"sub-{sub}/ses-02"
        confounds = derivatives / "fsl/confounds_tedana" / f"sub-{sub}"
        for metric in directory.rglob("*_desc-tedana_metrics.tsv"):
            if metric.parent != directory or metric.name.removesuffix("_desc-tedana_metrics.tsv") not in stems:
                raise ValueError(f"Unexpected Wave 2 TEDANA metrics: {metric}")
        for stem in stems:
            task, number = stem.split("_task-")[1].split("_run-")
            outputs = tedana_expected_outputs(derivatives, sub, "02", task, number)
            if all(p.is_file() and p.stat().st_size for p in outputs):
                present += 1
            elif (any(directory.glob(f"{stem}_*")) or
                  (confounds / f"{stem}_desc-TedanaPlusConfounds.tsv").exists()):
                raise ValueError(f"{stem}: incomplete TEDANA with existing outputs; preserved for review")
    return present


def summarize_qc(table, runs):
    expected = {stem for stems in runs.values() for stem in stems}
    selected = {}
    with table.open(newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if row["session"] != "02" or row["subject"] not in runs:
                continue
            stem = f"sub-{row['subject']}_ses-02_task-{row['task']}_run-{row['run']}"
            if stem in selected or row["qc_complete"] != "TRUE":
                raise ValueError(f"{stem}: duplicate or incomplete staged QC")
            selected[stem] = row
    if set(selected) != expected:
        raise ValueError("Staged ses-02 QC keys do not match the verified intake")
    for task in ("doors", "socialdoors", "ugr"):
        rows = [row for row in selected.values() if row["task"] == task]
        flagged = sum(row["imaging_qc_outlier"] == "TRUE" for row in rows)
        print(f"ses-02 {task}: {len(rows)} complete; {flagged} flagged (not exclusions)")
    for stem, row in sorted(selected.items()):
        if row["imaging_qc_outlier"] == "TRUE":
            print(f"QC FLAG {stem}: {row['outlier_reasons']}")


def finish(root, out, runs, excluded_root):
    verify_products(root, runs)
    present = check_resume_state(root, runs)
    count = sum(map(len, runs.values()))
    print(f"TEDANA output sets present before launch: {present}/{count}; missing: {count - present}")
    print(f"Staged reports: {out}", flush=True)
    subjects = out / "subjects.txt"
    subjects.write_text("".join(f"{sub}\n" for sub in sorted(runs)))
    batch = ["--sublist", subjects, "--session", "02"]
    expected = [*batch, "--expected-runs", str(count)]
    py = sys.executable
    run_stage(root, py, "code/fmriprep_geometry.py", "audit",
              "--report-prefix", out / "geometry", "--fail-on-outliers")
    run_stage(root, py, "code/fmriprep_geometry.py", "verify", "--audit-json", out / "geometry.json")
    if present < count:
        run_stage(root, "bash", "code/run_tedana.sh", *batch, "--jobs", str(min(5, len(runs))))
    run_stage(root, "bash", "code/check_tedana.sh", *expected)
    for mode in ("--preserve-existing", "--check"):
        run_stage(root, py, "code/genTedanaConfounds.py", *expected, mode)
    # The reference population is the whole cohort, not the new visits alone.
    for action in ("build", "check"):
        run_stage(root, py, "code/build_run_qc.py", action,
                  "--output-dir", out / "qc", "--excluded-source-root", excluded_root)
    summarize_qc(out / "qc/run_qc.tsv", runs)
    print(f"CHECK PASSED: {len(runs)} ses-02 visits, {count} runs; geometry, TEDANA, "
          "combined confounds and staged QC verified. No EVs, stats or exclusion changes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Process through fMRIPrep (default: preview)")
    mode.add_argument("--finish", action="store_true", help="Verify existing fMRIPrep, finish TEDANA "
                      "and confounds, and stage QC; never launch upstream processing")
    parser.add_argument("--also", nargs=2, metavar=("INTAKE", "SUBJECT:UGR_RUNS"),
                        help="Include one independently verified single-visit intake")
    parser.add_argument("intake", type=Path)
    parser.add_argument("specs", nargs="+", metavar="SUBJECT:UGR_RUNS")
    args = parser.parse_args()
    os.umask(0)
    os.environ["RF1_INCLUDE_SOURCE_EXCLUDED"] = "0"
    intake = args.intake.resolve()
    work = (PROJECT_ROOT / "work").resolve()
    excluded_root = Path(os.environ.get("SOURCEDATA_EXCLUSIONS_ROOT", DEFAULT_EXCLUSIONS_ROOT))
    with (work / ".wave2-intake.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "STOP: another Wave 2 intake or processing job is active.\n")
        runs = plan_batch(PROJECT_ROOT, intake, args.specs, args.also, excluded_root)
        if args.finish:
            os.environ["PATH"] = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
            for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
                os.environ[name] = "1"
            out = work / datetime.now().strftime("wave2-finish-%Y%m%d-%H%M%S-%f")
            out.mkdir()
            finish(PROJECT_ROOT, out, runs, excluded_root)
            return
        if not args.apply:
            print("Preview only: no derivative jobs launched.")
            return
        out = Path(tempfile.mkdtemp(prefix="processing-", dir=intake))
        process(PROJECT_ROOT, out, runs, excluded_root)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError, nib.filebasedimages.ImageFileError) as exc:
        sys.exit(f"CHECK FAILED: {exc}")
