#!/usr/bin/env python3
"""Recover only the December Shared Reward AFNI6 fixed-effects activation batch."""
import argparse
from collections import Counter
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import run_afni6_stats as stats
from run_afni6_stats import base, finish, read, require, wave

TASK_REV = "171054fae87eaaa8bdbb6ce8758b5b024727e8ab"
TIMING_REV = "61cbbd124db030f679de1f2befd1b5750ab5dd43"
LOG_REV = "e4b74c6688ba8ca21e43956611e4251183e8a662"
LOG = "logs/records/20261217-014453_afni6-stats-20261216-091249-sharedreward.md"
TIMING_FILES = {"code/L1stats.sh", "code/phase_resolved_activation.py"}
L2_TEMPLATE = "templates/L2_task-sharedreward_model-1_type-act.fsf"
TASK_FILES = TIMING_FILES | {"code/project_config.sh", "code/gen3colfiles.sh", "code/BIDSto3col.sh",
                             "templates/L1_task-sharedreward_model-1_type-act.fsf", L2_TEMPLATE}
CROSSWALK = "templates/CONTRAST_CROSSWALK.tsv"
RECEIPT = "no_tedana_l2_success.json"


def blob(repo, rev, path):
    return subprocess.check_output(["git", "-C", repo, "show", f"{rev}:{path}"])


def original_attempts(project):
    # Never infer permission to launch from a missing directory alone.
    log = blob(project, LOG_REV, LOG).decode()
    pattern = r"(sub-\d+_ses-01_L2-sharedreward)"
    started = set(re.findall("^FITTING " + pattern + "$", log, re.M))
    done = set(re.findall("^COMPLETED " + pattern + "$", log, re.M))
    failed = set(re.findall("^L2 FAILED " + pattern + ": Frozen input changed;", log, re.M))
    interrupted = started - done
    require(len(done) == 177 and done <= started and len(failed) == 132 and not done & failed
            and interrupted <= failed and interrupted == {f"sub-{s}_ses-01_L2-sharedreward"
                                                          for s in ("11435", "11440", "11451")},
            "Unexpected original launch history")
    return done, interrupted, failed - started


class TaskSnapshot:
    """Resolve historical code, never scientific inputs, from verified Git blobs."""

    def __init__(self, repo, frozen, directory):
        self.repo = repo
        self.root = directory
        self.records = {r["path"]: r for r in frozen}
        require(len(frozen) == len(TASK_FILES) and set(self.records) == {str(repo / f) for f in TASK_FILES},
                "Unexpected frozen task code manifest")
        self.signatures = []
        for name in sorted(TASK_FILES | {CROSSWALK}):
            path = repo / name
            pinned = directory / name
            pinned.parent.mkdir(exist_ok=True)
            pinned.write_bytes(blob(repo, TASK_REV, name))
            original = base.signature(pinned)
            live = base.signature(path)
            self.signatures.extend([original, live])
            if name == CROSSWALK:
                require(original["sha256"] == live.get("sha256"), "Shared Reward contrast crosswalk changed")
                continue
            saved = self.records[str(path)]
            require((saved["size"], saved["sha256"]) == (original["size"], original["sha256"]),
                    f"Original task code not reproduced by {TASK_REV}: {name}")
            if live != saved:
                change = "metadata only" if live.get("sha256") == saved["sha256"] else "content"
                print(f"FROZEN DIFFERENCE {name}: {change}; original={saved['sha256'][:12]} "
                      f"live={live.get('sha256', 'missing')[:12]}")
                require(name in TIMING_FILES and path.is_file() and not path.is_symlink()
                        and (change == "metadata only" or path.read_bytes() == blob(repo, TIMING_REV, name)),
                        f"Not a reviewed timing update: {name}")
                print(f"Verified {name}: {change if change == 'metadata only' else TIMING_REV[:8]}; "
                      f"live mtime={datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()}")
        print(f"Original task code verified at {TASK_REV}; both activation templates unchanged.")

    def verify_inputs(self, job):
        require(job["task"] == "sharedreward" and job["root"] == str(self.repo), "Wrong task repository")
        base.verify_signatures(self.signatures)
        seen = set()
        for record in job["inputs"]:
            path = record["path"]
            if path in self.records:
                require(record == self.records[path], f"Different frozen task version: {path}")
                seen.add(path)
            else:
                require(base.signature(path) == record, f"{job['key']}: changed input {Path(path).name}")
        require(seen == self.records.keys() - {str(self.repo / L2_TEMPLATE)}, "Incomplete L1 code lineage")


def check_plan(project, state, repo, attempts):
    excluded = Path(os.environ.get("SOURCEDATA_EXCLUSIONS_ROOT", wave.ev.DEFAULT_EXCLUSIONS_ROOT))
    rows = stats.registry(project, excluded)
    keys, held = stats.select(project, "sharedreward", rows)
    saved = read(state / "l1-status.json")
    runs = saved["runs"]
    require(saved["launched"] and not saved["failed"] and len(keys) == 655 and len(held) == 13
            and [stats.audit.key(j) for j in runs] == keys
            and saved["held"] == [list(k) + [v] for k, v in held.items()], "Selection or L1 status drift")
    for job in runs:
        key = stats.audit.key(job)
        require(job["root"] == str(repo) and job["key"] == stats.measure.label(job)
                and job["bold"] == rows[key]["bold"] and job["original"] == rows[key]["original"],
                f"Unexpected L1 lineage: {key}")
    plan = read(state / "l2-preflight/plan.json")
    expected = set.union(*attempts)
    selected = set(keys)
    require(len(plan["pairs"]) == 309 and len(plan["unpaired_l1"]) == 37
            and {p["key"] for p in plan["pairs"]} == expected
            and {f"sub-{sub}_ses-{ses}_L2-sharedreward" for sub, ses, task, run in keys
                 if run == "1" and (sub, ses, task, "2") in selected} == expected,
            "Original pairing changed")
    # The normal planner can create absent FSFs. Require every original before comparing.
    for key in expected:
        path = state / "l2-preflight" / (key + ".fsf")
        require(path.is_file() and path.resolve() == path, f"Missing or redirected frozen design: {key}")
    require(stats.l2.plan(state, runs, stats.VARIANT, allow_incomplete=True) == plan,
            "L2 design, pairing, or template changed")
    return {j["key"]: j for j in runs}, plan, rows


def inspect_pair(pair, jobs, state, snapshot, attempts):
    done, interrupted, unstarted = attempts
    key = pair["key"]
    out = Path(pair["output"])
    receipt = out / RECEIPT
    if os.path.lexists(receipt):
        require(receipt.is_file() and not receipt.is_symlink(), f"Invalid success record: {key}")
        require(stats.execute_l2(pair, jobs, state, (), False, snapshot=snapshot) == "reused",
                f"Unverified L2: {key}")
        require([r["path"] for r in read(receipt)["outputs"]] == [str(p) for p in finish.l2_products(pair)],
                f"Incomplete L2 receipt: {key}")
        return "reused", None
    require(key not in done, f"Previously completed L2 missing its receipt: {key}")
    if key in unstarted:
        require(stats.execute_l2(pair, jobs, state, (), False, snapshot=snapshot) == "ready",
                f"Unexpected existing L2: {key}")
        return "ready", None

    # These three returned successfully from FEAT and reached post-fit lineage
    # verification. A new fit is never permitted, even if the directory is gone.
    require(key in interrupted and out.is_dir() and out.resolve() == out
            and not list(out.parent.glob(out.stem + "+*.gfeat")), f"Missing or competing L2 preserved: {key}")
    base.verify_signatures(pair["code"])
    deps = stats.dependencies(pair, jobs, snapshot=snapshot)
    outputs = [base.signature(p) for p in finish.l2_products(pair)]
    require((out / "design.fsf").read_bytes() == Path(pair["rendered"]).read_bytes(),
            f"Unreceipted L2 differs from rendered design: {key}")
    stats.validate_fitted_l2(pair, jobs, snapshot=snapshot)
    base.verify_signatures(outputs)
    return "recover", dict(job=pair, dependencies=deps, outputs=outputs,
                           recovery=dict(original_log=LOG_REV, task_revision=TASK_REV, refitted=False))


def record_verified(payload, jobs, snapshot):
    pair = payload["job"]
    out = Path(pair["output"])
    base.verify_signatures(pair["code"] + payload["outputs"])
    require(stats.dependencies(pair, jobs, snapshot=snapshot) == payload["dependencies"],
            f"Parents changed before recording {pair['key']}")
    # Publish atomically without replacing a receipt that appeared during review.
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        staged = Path(tmp) / RECEIPT
        staged.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        os.link(staged, out / RECEIPT)
    print(f"RECOVERED {pair['key']}: validated existing FEAT output; no refit")


def recover(project, directory, lock_fds, launch, workers):
    state = project / stats.STATE / "sharedreward"
    repo = project.parent / "rf1-sra-sharedreward"
    require(state.resolve() == state and repo.resolve() == repo, "Redirected project or state")
    attempts = original_attempts(project)
    paths = [state / f for f in ("task-code.json", "l1-status.json", "l2-preflight/plan.json")]
    anchors = [base.signature(p) for p in paths]
    snapshot = TaskSnapshot(repo, read(paths[0]), directory)
    jobs, plan, rows = check_plan(project, state, repo, attempts)
    print("Checking all 655 L1s, 309 L2 plans and 37 single runs before any writes to derivatives.")
    for single in plan["unpaired_l1"]:
        require(wave.verify_ready(jobs[single["key"]], snapshot=snapshot), "Unverified single-run L1")
    pending, verified = [], []
    for i, pair in enumerate(plan["pairs"], 1):
        try:
            action, payload = inspect_pair(pair, jobs, state, snapshot, attempts)
        except Exception as exc:
            raise ValueError(f"{pair['key']}: {exc}") from exc
        if action == "ready":
            pending.append(pair)
        elif action == "recover":
            verified.append(payload)
        if i % 25 == 0:
            print(f"Preflight: {i}/309 pairs")
    print(f"PREFLIGHT PASSED: {309-len(pending)-len(verified)} receipted, {len(verified)} existing fits "
          f"to record, {len(pending)} missing fits to launch.")
    if not launch:
        return
    base.verify_signatures(anchors + snapshot.signatures)
    for payload in verified:
        record_verified(payload, jobs, snapshot)

    def fit(pair):
        base.verify_signatures(anchors)
        require(pair["key"] in attempts[2], "Not authorized to fit a previously started L2")
        return stats.execute_l2(pair, jobs, state, lock_fds, True, snapshot=snapshot)

    if pending:
        results = wave.batch("L2", pending, fit, workers)
        print(f"New launch outcomes: {dict(Counter(results))}")
    print("Final verification of all 309 L2 receipts and 37 unpaired L1s")
    base.verify_signatures(anchors + snapshot.signatures)
    require(check_plan(project, state, repo, attempts)[2] == rows, "Registry changed during recovery")
    for pair in plan["pairs"]:
        require(stats.execute_l2(pair, jobs, state, (), False, snapshot=snapshot) == "reused",
                f"Missing final L2: {pair['key']}")
    for single in plan["unpaired_l1"]:
        require(wave.verify_ready(jobs[single["key"]], snapshot=snapshot), "Unverified single-run L1")
    base.verify_signatures(anchors + snapshot.signatures)
    print("CHECK PASSED: Shared Reward activation L1=655, L2=309, single L1=37. "
          "No L1 refits, nPPI, L3 or exclusion changes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--jobs", choices=range(1, 9), type=int, default=3)
    args = parser.parse_args()
    project = args.project.resolve()
    os.umask(0)
    try:
        stats.setup_fsl()
        with (project / "work/.afni6-stats.lock").open("a") as batch, \
                (project / "work/.wave2-intake.lock").open("a") as intake, \
                tempfile.TemporaryDirectory(dir=project / "work") as directory:
            for lock in (batch, intake):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            recover(project, Path(directory), (batch.fileno(), intake.fileno()), args.launch, args.jobs)
    except Exception as exc:
        print(f"CHECK FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
