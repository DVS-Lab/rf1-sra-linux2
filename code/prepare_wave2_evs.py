#!/usr/bin/env python3
"""Generate canonical Wave 2 EVs and dry-run activation only. Never launch FEAT."""
import argparse
from collections import Counter
from datetime import datetime
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import numpy as np

import audit_task_availability as audit
from check_wave2_stage import check_images
from make_repair_runlists import DEFAULT_EXCLUSIONS_ROOT, PROJECT_ROOT
from participants import exclusions, read_tsv
from run_no_tedana_l1 import ev_paths


def reviewed_keys(root, finish, specs, excluded):
    counts = {}
    for spec in specs:
        if not re.fullmatch(r"[0-9]{5}:[12]", spec) or spec[:5] in counts:
            raise ValueError("Use unique SUBJECT:UGR_RUNS pairs")
        counts[spec[:5]] = int(spec[-1])
    if sorted(counts) != sorted((finish / "subjects.txt").read_text().splitlines()):
        raise ValueError("Subject list differs from the finished batch")
    blocked = exclusions(excluded)
    expected = set()
    for sub, n in counts.items():
        if f"sub-{sub}" in blocked:
            raise ValueError("Source exclusion: stop before generating EVs")
        check_images(root, sub, n)
        expected.update((sub, "02", task, "1") for task in ("socialdoors", "doors", "ugr"))
        if n == 2:
            expected.add((sub, "02", "ugr", "2"))

    # Match the verified inventory by key only. No imaging flag is a selection rule.
    qc = audit.indexed(read_tsv(finish / "qc/run_qc.tsv")[1])
    if expected != {k for k in qc if k[0] in counts and k[1] == "02"}:
        raise ValueError("Staged Wave 2 run identities differ from requested runs")
    flagged = sum(qc[k]["imaging_qc_outlier"] == "TRUE" for k in expected)
    print(f"Staged QC: {flagged}/{len(expected)} flagged; no filtering by QC")
    holds = audit.indexed(read_tsv(root / "code/task_availability_holds.tsv")[1])
    path = root / "qc/run_disposition.tsv"
    decisions = audit.indexed(read_tsv(path)[1]) if path.exists() else {}
    for key in sorted(expected):
        if key in holds or (key in decisions and decisions[key]["decision"] != "include"):
            raise ValueError(f"{key}: reviewed hold or non-include disposition; no change made")
    return sorted(expected)


def reviewed_runs(root, finish, specs, excluded):
    durations = {}
    for key in reviewed_keys(root, finish, specs, excluded):
        paths = audit.input_paths(root, *key)
        states = {name: audit.file_state(p) for name, p in paths.items()}
        if set(states.values()) != {"present"}:
            raise ValueError(f"{key}: unavailable inputs: {states}")
        volumes, tr, _, issues = audit.validate_inputs(paths, states, key[2])
        if issues:
            raise ValueError(f"{key}: {issues}")
        durations[key] = volumes * tr
    return durations


def run(repo, env, *cmd):
    subprocess.run(cmd, cwd=repo, env=env, check=True, stdin=subprocess.DEVNULL)


def inspect_evs(stage, key, seconds, events):
    row = dict(zip(audit.KEY, key))
    required = ev_paths(stage, row)
    files = [p for p in required if p.exists()]
    counts = Counter()
    constant_modulators = []
    for p in files:
        if not p.stat().st_size:
            raise ValueError(f"{key}: empty EV {p.name}")
        data = np.loadtxt(p, ndmin=2)
        counts[p.stem.split("_", 1)[1]] = len(data)
        if (data[:, 0] < 0).any() or (data[:, 0] + data[:, 1] > seconds + .01).any():
            raise ValueError(f"{key}: EV outside BOLD acquisition: {p.name}")
        if p.name.endswith("_pmod.txt"):
            constant = np.loadtxt(p.with_name(p.name.replace("_pmod.", "_constant.")), ndmin=2)
            if not np.array_equal(data[:, :2], constant[:, :2]):
                raise ValueError(f"{key}: timing mismatch for modulator: {p.name}")
            if np.ptp(data[:, 2]) == 0:
                constant_modulators.append(p.name)
    source = Counter(r["trial_type"] for r in read_tsv(events)[1])
    if key[2] == "ugr":
        responded = sum(n for name, n in counts.items() if name.endswith(("_high_constant", "_low_constant")))
        if (responded != source["decision"] or responded != counts["rt_constant"]
                or counts["missed_trial"] != source["missed_decision"]):
            raise ValueError(f"{key}: UGR EV trial counts differ from BIDS")
    elif any(counts[name] != source[name] for name in ("decision", "decision-missed", "win", "loss")):
        raise ValueError(f"{key}: Doors EV trial counts differ from BIDS")
    return files, constant_modulators


def validate_evs(stage, key, seconds, events):
    files, constants = inspect_evs(stage, key, seconds, events)
    if constants:
        raise ValueError(f"{key}: zero-variance modulator: {constants}")
    return files


def stage_task(root, repo, stage, sublist, excluded, durations, ugr):
    env = dict(os.environ, RF1_SRA_UPSTREAM_ROOT=str(root), BIDS_ROOT=str(root / "bids"),
               FMRIPREP_ROOT=str(root / "derivatives/fmriprep"),
               CONFOUNDS_ROOT=str(root / "derivatives/fsl/confounds_tedana"),
               FSL_DERIVATIVES_ROOT=str(repo / "derivatives/fsl"),
               EV_FILES_ROOT=str(repo / "derivatives/fsl/EVfiles"))
    stage.mkdir()
    manifest = stage / "L1-ready.tsv"
    run(repo, env, sys.executable, "code/build_L1_manifest.py", "--sublist", sublist,
        "--sessions", "02", "--source-exclusions-root", excluded,
        "--output", manifest, "--missing-output", stage / "L1-missing.tsv")
    rows = read_tsv(manifest)[1]
    if ugr:
        for row in rows:
            row["task"] = "ugr"
    expected = {key for key in durations if (key[2] == "ugr") == ugr}
    if set(audit.indexed(rows)) != expected:
        raise ValueError(f"{repo.name}: ready manifest differs from acquired runs; see {stage}")
    print(f"MANIFEST PASSED: {repo.name} {len(expected)} runs; QC flags not filtered")
    scratch = stage / "derivatives/fsl"
    run(repo, dict(env, FSL_DERIVATIVES_ROOT=str(scratch), EV_FILES_ROOT=str(scratch / "EVfiles")),
        "bash", "code/run_gen3colfiles.sh", "--manifest", manifest, "--jobs", "5")
    pending = {}
    for key in sorted(expected):
        events = audit.input_paths(root, *key)["events"]
        files = validate_evs(stage, key, durations[key], events)
        dest = repo / files[0].parent.relative_to(stage)
        names = {p.name for p in files}
        if any(p.name not in names for p in dest.glob(f"run-{key[3]}_*.txt")):
            raise ValueError(f"{key}: unexpected existing EVs; preserved for review")
        for src in files:
            target = dest / src.name
            if target.is_symlink() or (target.exists() and target.read_bytes() != src.read_bytes()):
                raise ValueError(f"Conflicting existing EV preserved: {target}")
            pending[target] = src
        print(f"EV PASSED: {' '.join(key)} ({len(files)} files)")
    return pending, manifest, env


def install(files):
    # Link from the destination filesystem, never replace a competing writer's EV.
    added = 0
    for dest, src in files.items():
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dest.parent) as tmp:
                tmp.write(src.read_bytes())
                tmp.flush()
                os.fchmod(tmp.fileno(), 0o666)
                os.link(tmp.name, dest)
            added += 1
        if dest.is_symlink() or dest.read_bytes() != src.read_bytes():
            raise ValueError(f"Installed EV verification failed: {dest}")
    print(f"EV installation verified: {added} new, {len(files) - added} identical reused")


def prepare(root, finish, specs, excluded):
    durations = reviewed_runs(root, finish, specs, excluded)
    out = root / "work" / datetime.now().strftime("wave2-evs-%Y%m%d-%H%M%S-%f")
    out.mkdir()
    print(f"Run manifests and staged EVs: {out}")
    sublist = finish / "subjects.txt"
    pending, plans = {}, []
    for task in ("ugr", "socdoors"):
        repo = root.parent / f"rf1-sra-{task}"
        files, manifest, env = stage_task(root, repo, out / task, sublist, excluded, durations, task == "ugr")
        pending.update(files)
        plans.append((repo, manifest, env))
    install(pending)
    for repo, manifest, env in plans:
        run(repo, env, "bash", "code/run_L1stats.sh", "--manifest", manifest, "--ppi", "0", "--dry-run")
    print(f"CHECK PASSED: {len(durations)} ses-02 runs; EVs validated and activation L1 dry runs passed. "
          "No FEAT jobs or exclusion changes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("finish", type=Path, help="Verified work/wave2-finish-* directory")
    parser.add_argument("specs", nargs="+", metavar="SUBJECT:UGR_RUNS")
    args = parser.parse_args()
    os.umask(0)
    os.environ["PATH"] = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
    os.environ["RF1_INCLUDE_SOURCE_EXCLUDED"] = "0"
    work = PROJECT_ROOT / "work"
    finish = args.finish.resolve()
    if finish.parent != work.resolve() or not finish.name.startswith("wave2-finish-"):
        parser.error("Use the verified Wave 2 finish directory under work/")
    excluded = Path(os.environ.get("SOURCEDATA_EXCLUSIONS_ROOT", DEFAULT_EXCLUSIONS_ROOT))
    with (work / ".wave2-intake.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prepare(PROJECT_ROOT, finish, args.specs, excluded)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"CHECK FAILED: {exc}")
