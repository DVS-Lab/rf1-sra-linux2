"""Fill absent MRIQC 26 BOLD visits and validate a single-release cohort QC refresh."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import build_run_qc as qc
import mriqc26 as mq

ROOT = mq.ROOT
EXCLUDED = Path("/ZPOOL/data/sourcedata/sourcedata/rf1-sra-exclusions")


def inventory(root, excluded, expected):
    if not excluded.is_dir() or (root / "repair.json").exists():
        raise ValueError("Expected production project and source exclusions")
    policy = qc.load_policy(root / "qc/qc_policy.json")
    runs, _ = qc.inventory_bids_runs(root / "bids", set(policy["task_map"]), excluded)
    if len(runs) != expected or any(len(paths) != 1 for paths in runs.values()):
        raise ValueError(f"Expected {expected} unique runs, found {len(runs)}; review inventory")
    visits = defaultdict(set)
    for key, paths in sorted(runs.items()):
        visits[key.subject, key.session].add(paths[0])
    return dict(visits)


def classify(root, visit, images):
    bids = root / "bids"
    out = root / "derivatives" / mq.DIRECTORY
    scans = [p for _, p in mq.paths(bids, *visit, ["bold"])]
    if {p for p in scans if "_echo-2_part-mag_" in p.name} != images:
        raise ValueError(f"Unexpected BIDS images for {visit}")
    products = [p for img in scans for p in mq.products(img, bids, out)]
    if any(p.is_symlink() or p.parent.resolve() != p.parent for p in products):
        raise ValueError(f"Linked MRIQC output for {visit}")
    if not any(p.exists() for p in products):
        return "missing"
    # Participant MRIQC operates on the whole BOLD visit, not just echo 2.
    if mq.issues(bids, out, *visit, ["bold"]):
        return "hold"
    for img in images:
        flat = mq.products(img, bids, out)[2]
        if qc.extract_mriqc([flat])[1]:
            return "hold"
    return "complete"


def audit(root, visits):
    groups = {"missing": [], "complete": [], "hold": []}
    for visit, images in visits.items():
        groups[classify(root, visit, images)].append(visit)
    for status, keys in groups.items():
        print(f"{status}: {len(keys)} visits, {sum(len(visits[k]) for k in keys)} runs")
    for sub, ses in groups["hold"]:
        print(f"HOLD sub-{sub} ses-{ses}: partial, stale or invalid IQMs; preserved")
    return groups


def worker(root, visit, images, work, locks):
    sub, ses = visit
    if classify(root, visit, images) != "missing":
        raise ValueError(f"Visit changed before launch: {visit}")
    if shutil.disk_usage(root / "derivatives").free < 250 * 1024**3:
        raise ValueError("Below 250 GiB reserve; stop new visits")
    log = work / f"{sub}-{ses}.log"
    with log.open("x") as stream:
        subprocess.run(["bash", "code/mriqc.sh", sub, ses], cwd=root,
                       env=dict(os.environ, RF1_MRIQC_MODALITIES="bold"),
                       stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                       pass_fds=locks, check=True)
    if classify(root, visit, images) != "complete":
        raise ValueError(f"Unverified visit; inspect {log}")


def refresh(root, work):
    canonical = root / "qc"
    stage = work / "staged"
    def run(script, action, *args):
        subprocess.run([sys.executable, "-Bu", f"code/{script}.py", action, *args],
                       cwd=root, check=True)

    run("build_run_qc", "build", "--output-dir", stage)
    run("build_run_qc", "check", "--output-dir", stage)
    shutil.copytree(canonical, work / "qc-before", symlinks=True)
    qc.commit_outputs(stage, canonical)
    run("build_run_qc", "check")
    run("build_scanner_era_qc", "build", "--overwrite")
    run("build_scanner_era_qc", "check")


def migrate(root, work, jobs, locks):
    visits = inventory(root, EXCLUDED, 2809)
    groups = audit(root, visits)
    if sum(len(visits[v]) for v in groups["missing"]) > 2437:
        raise ValueError("More than 2437 absent runs; check the existing MRIQC directory")
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        tasks = {pool.submit(worker, root, v, visits[v], work, locks): v for v in groups["missing"]}
        for i, future in enumerate(as_completed(tasks), 1):
            try:
                future.result()
            except Exception:
                for other in tasks:
                    other.cancel()
                print(f"STOP: inspect {tasks[future]} under {work}. Active visits will finish.")
                raise
            print(f"Verified {tasks[future]} ({i}/{len(tasks)})")
    if inventory(root, EXCLUDED, 2809) != visits or len(audit(root, visits)["complete"]) != len(visits):
        raise ValueError("Inventory changed or holds remain; canonical QC not updated")
    print("All 2809 MRIQC 26.1.1 echo-2 runs verified. Refreshing QC.")
    refresh(root, work)
    print("CHECK PASSED: 2809 runs; cohort and scanner-era QC verified. No exclusions changed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=4)
    args = parser.parse_args()
    os.umask(0)
    os.environ.update(RF1_MRIQC_LEGACY="0", SOURCEDATA_EXCLUSIONS_ROOT=str(EXCLUDED),
                      MRIQC_IMAGE=f"/ZPOOL/data/tools/{mq.DIRECTORY}.sif")
    with ExitStack() as stack:
        locks = []
        for name in ("mriqc-migration.lock", ".wave2-intake.lock", "qc-smoothness-refresh.lock"):
            handle = stack.enter_context((ROOT / "work" / name).open("a"))
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locks.append(handle.fileno())
        work = Path(tempfile.mkdtemp(dir=ROOT / "work", prefix="mriqc26-refresh-"))
        print(f"Visit logs and QC backup: {work}")
        migrate(ROOT, work, args.jobs, tuple(locks))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"CHECK FAILED: {exc}")
