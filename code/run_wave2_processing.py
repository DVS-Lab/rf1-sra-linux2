#!/usr/bin/env python3
"""Process only verified new Wave 2 visits from one intake, through fMRIPrep."""
import argparse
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


def process(root, out, runs, excluded_root):
    def run(*cmd):
        print("STAGE:", *cmd, flush=True)
        subprocess.run(cmd, cwd=root, check=True, stdin=subprocess.DEVNULL)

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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Launch after preflight (default: preview)")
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
