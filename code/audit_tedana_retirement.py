"""Verify preserved TEDANA history and report a dry run. No removal operations."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import time

import freeze_tedana as fr
from freeze_tedana import require, safe, regular, dump, load, sha
import install_reviewed_repairs as repair
import report_tedana_cohort_eras as eras

LOGS = (
    "20261022-114641_tedana-cohort-pca-resume8-20261022-114641.md",
    "20261025-094314_reviewed-install-v3-20261025-094314.md",
    "20261120-102748_tedana-era-results-20261120-102748.md",
)
LINEAGE = "71c54c6abaee2887aa2a10abbb25bf39fdea2314386bfcd4f0aba1a2edde8c61"
SUMMARY = "2f82217e07d6181f28318b5e1a5e707a0e7797df74d1d3acf9a94c14bf55eb2c"
TASKS = ("rf1-sra-socdoors", "rf1-sra-sharedreward", "rf1-sra-ugr", "rf1-sra-trust",
         "sharedreward-aging", "rf1-sra-denoising", "rf1-sra-denoising-p3")
ROOT_FILES = ("manifest.json", "validation.json", "component_summary.tsv")


def now():
    return datetime.now(timezone.utc).isoformat()


def store_copy(source, target, expected):
    require(sha(safe(source)) == expected, "source evidence mismatch")
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)
    require(sha(target) == expected, "evidence copy failed")


def protected_changes(plan):
    changed = {}
    for n, expected in plan["protected"].items():
        p = safe(n)
        actual = repair.stamp(p) if p.exists() else None
        if expected != actual:
            changed[n] = {"historical": expected, "observed": actual}
    return changed


def verify_repair(project, plan, out):
    archive = project / fr.REPAIR
    history = archive / "historical-cohort"
    store_copy(archive / "installation.json", out / "installation.json", fr.INSTALL_SHA)
    store_copy(history / "input-lineage.json", out / "input-lineage.json", LINEAGE)
    lineage = load(out / "input-lineage.json")
    require(lineage["inputs"] == plan["cohort_lineage"]
            and lineage["affected_run_keys"] == plan["cohort_affected_keys"], "wrong lineage")
    for x in lineage["inputs"].values():
        require(sha(safe(archive / x["archive"])) == x["sha256"], "lost pre-repair input")
    def installed(item):
        name, row = item
        require(repair.sha(repair.child(project, name)) == row["sha256"], "installed bytes differ")
    def original(row):
        repair.verify_original(repair.original_location(archive, row["archive"]), row)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(installed, plan["installs"].items()))
        list(pool.map(original, plan["originals"].values()))
    for subject in repair.SPECS:
        actual = {n for n in repair.subject_files(project, subject) if repair.product(n, subject)}
        require(actual == {n for n in plan["installs"] if repair.product(n, subject)},
                "unexpected repair product")
    installed_paths = {str(project / n) for n in plan["installs"]}
    require(not any(os.path.lexists(n) for n in plan["remove"] if n not in installed_paths),
            "previously retired path reappeared")
    require(repair.freesurfer_snapshot(project) == plan["freesurfer"], "FreeSurfer snapshot differs")
    changed = protected_changes(plan)
    dump(out / "protected-drift.json", changed)
    return {"installed": len(plan["installs"]), "originals": len(plan["originals"]),
            "historical_inputs": len(lineage["inputs"]), "protected_changes": len(changed)}


def validate_fit(key, receipt, rows, inputs):
    _, config, unit = key.split("/")
    require(config in eras.METHODS and unit in inputs, "unrecognized fit")
    contract = receipt["contract"]
    require(contract["inputs"] == inputs[unit]["inputs"]
            and contract["tedana_version"] == "26.0.3" and contract["command"],
            "wrong fit inputs or version")
    prefix = key + "/"
    listed = {name[len(prefix):] for name in rows if name.startswith(prefix)
              and "/" not in name[len(prefix):]}
    require(listed == set(receipt["outputs"]) | {"cohort_success.json"}, "fit inventory differs")
    for filename, expected in receipt["outputs"].items():
        row = rows[prefix + filename]
        require(row["stamp"] == [expected["size"], expected["mtime_ns"]], "fit stamp differs")
        if not fr.image(filename):
            require(row["sha256"] == expected["sha256"], "original fit digest differs")
    return unit, config, receipt["optcom_data_sha256"]


def inspect_shard(dest, k, keys, by_dir, anchor, inputs):
    folder = safe(dest / "shards" / k)
    seal = folder / "complete.json"
    require(sha(seal) == anchor, "shard receipt changed")
    meta = load(seal)
    require(meta["installation"] == fr.INSTALL_SHA, "wrong installation")
    path, bundle = fr.shard_paths(folder, meta)
    rows = load(path)
    fr.check_rows(rows, keys, by_dir)
    expected = {n: r["sha256"] for n, r in rows.items() if not fr.image(n)}
    fits, summary = [], {}
    with tarfile.open(bundle, "r:") as tar:
        for m in tar:
            require(m.isfile() and m.name in expected, "unexpected tar member")
            data = tar.extractfile(m).read()
            require(hashlib.sha256(data).hexdigest() == expected.pop(m.name), "bad archive bytes")
            if m.name in ROOT_FILES:
                summary[m.name] = data
            elif m.name.startswith("benchmark/") and m.name.endswith("/cohort_success.json"):
                fits.append(validate_fit(m.name.rsplit("/", 1)[0], json.loads(data), rows, inputs))
    require(not expected and len(fits) == sum(n.startswith("benchmark/") for n in keys),
            "missing archived output or fit receipt")
    return rows, fits, summary


def replay(project, out, summary):
    require(set(summary) == set(ROOT_FILES), "incomplete replay inputs")
    for n, blob in summary.items():
        with (out / n).open("xb") as f:
            f.write(blob)
        if n != "component_summary.tsv":
            require(sha(out / n) == sha(project / fr.REPAIR / "historical-cohort" / n),
                    "historical copy mismatch")
    require(sha(out / "component_summary.tsv") == SUMMARY, "changed component summary")
    pairs = eras.read_paired(out)
    table = io.StringIO()
    eras.report(pairs, table)
    require(len(pairs) == 2781 and table.getvalue().strip() in (out / LOGS[-1]).read_text(),
            "era report replay mismatch")
    with (out / "replayed-era.tsv").open("x") as f:
        f.write(table.getvalue())
    return len(pairs)


def archive_check(project, dest, out, plan, by_dir, anchor):
    parts = fr.chunks(by_dir)
    p = dest / "preservation.json"
    require(sha(p) == anchor, "wrong preservation manifest")
    record = load(p)
    require(record["installation"] == fr.INSTALL_SHA and record["shards"].keys() == parts.keys(),
            "wrong archive scope")
    inputs = {r["run_key"]: r for r in load(project / fr.REPAIR / "historical-cohort/manifest.json")["rows"]}
    results = defaultdict(dict)
    extracted = {}
    totals = Counter()
    def inspect(k):
        return inspect_shard(dest, k, parts[k], by_dir, record["shards"][k], inputs)
    with (out / "images-on-hold.jsonl").open("x") as images, ThreadPoolExecutor(3) as pool:
        for k, (rows, fits, summary) in zip(parts, pool.map(inspect, parts)):
            for unit, config, optcom in fits:
                require(config not in results[unit], "duplicate fit")
                results[unit][config] = optcom
            extracted.update(summary)
            for name, row in rows.items():
                group = "images" if fr.image(name) else "kept"
                totals[group] += 1
                totals[group + "_allocated"] += row["allocated"]
                if group == "images":
                    images.write(json.dumps(dict(row, relative_path=name)) + "\n")
            print("ARCHIVE VERIFIED", k, flush=True)
    require(totals["images"] == fr.IMAGES and totals["images"] + totals["kept"] == fr.TOTAL,
            "incorrect image count")
    require(results.keys() == inputs.keys() and all(set(r) == set(eras.METHODS)
            and len(set(r.values())) == 1 for r in results.values()), "unpaired or inconsistent fits")
    totals["paired_runs"] = replay(project, out, extracted)
    return dict(totals)


def live_inventory(root, by_dir):
    fr.check_layout(root, by_dir)
    def visit(key):
        seen = set()
        for p in fr.entries(root, key):
            n = p.relative_to(root).as_posix()
            fr.matching(p, by_dir[key].get(n))
            seen.add(n)
        require(seen == by_dir[key].keys(), "missing original cohort file")
        return len(seen)
    with ThreadPoolExecutor(6) as pool:
        return sum(pool.map(visit, by_dir))


def activity(root):
    hits, denied = [], 0
    for proc in Path("/proc").glob("[0-9]*"):
        if int(proc.name) == os.getpid():
            continue
        try:
            cmd = (proc / "cmdline").read_bytes().split(b"\0")
            if any(os.path.basename(s) in (b"benchmark_tedana_cohort.py", b"revise_tedana_cohort.py",
                                           b"install_reviewed_repairs.py") for s in cmd):
                hits.append(proc.name)
            for fd in [proc / "cwd", *(proc / "fd").iterdir()]:
                try:
                    target = Path(os.readlink(fd))
                except FileNotFoundError:
                    continue
                if root in target.parents or target == root:
                    hits.append(proc.name)
                    break
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            denied += 1
    return {"visible_users_of_tree": sorted(set(hits)), "inaccessible_processes": denied}


def find_links(folder, target):
    hits = []
    todo = [folder]
    while todo:
        with os.scandir(todo.pop()) as items:
            for item in items:
                if item.is_symlink():
                    resolved = Path(item.path).resolve()
                    if resolved == target or target in resolved.parents or resolved in target.parents:
                        hits.append(item.path)
                elif item.is_dir(follow_symlinks=False):
                    todo.append(item.path)
    return hits


def dependencies(project):
    found, ran, failures = [], [], []
    for name in TASKS:
        p = project.parent / name
        try:
            safe(p)
            cmd = ["git", "-C", str(p), "grep", "-I", "-l", "-F", "cohort-pca-v1",
                   "--", "code", "config", "templates", "resources", "logs/runlists"]
            result = subprocess.run(cmd, capture_output=True, text=True)
            require(result.returncode in (0, 1), "cannot inspect tracked files")
            found.extend(str(p / n) for n in result.stdout.splitlines())
            for part in ("derivatives", "code", "resources", "templates", "masks"):
                path = p / part
                if path.is_dir():
                    found.extend(find_links(safe(path), project / fr.COHORT))
            ran.append(name)
        except (OSError, ValueError, RuntimeError) as exc:
            failures.append([name, str(exc)])
    return {"review_paths": found, "completed": ran, "incomplete": failures}


def evidence(project, out):
    """Pin external handoffs without redistributing their data."""
    recorded = {}
    def pin(path, expected=None):
        data = safe(path).read_bytes()
        checksum = hashlib.sha256(data).hexdigest()
        require(not expected or checksum == expected, "external checksum mismatch")
        require(b"cohort-pca-v1" not in data, "cohort reference in external evidence")
        recorded[str(path)] = checksum
    p = project.parent / "sharedreward-aging/derivatives/nuisance-pilot"
    for label, folders in (
        ("fd05-pairs-20261218-1946", ("technical-comparison", "roi-precision")),
        ("fd05-abc-20261218-2129", ("comparison",)),
        ("vs-fd05-20261218-2315", ("vs-ds003745", "vs-rf1")),
    ):
        for folder in folders:
            d = p / label / folder
            seal = safe(d / "complete.json")
            r = load(seal)
            require(r["status"] == "passed" and r["reports"], "incomplete nuisance report")
            pin(seal)
            pin(d.parent / "plan.json", r["plan"])
            for name, expected in r["reports"].items():
                require(Path(name).name == name, "not a report name")
                pin(d / name, expected)
    for name, plan in (("rf1-sra-denoising", "2f948ef79ac5d419"),
                       ("rf1-sra-denoising-p3", "3fa43fa418e4440b")):
        d = project.parent / name / "work" / plan
        pointer = safe(d / "latest-handoff.json")
        rec = load(pointer)
        folder = safe(rec["directory"])
        require(rec["complete"] and rec["plan"] == plan and folder.parent == d / "runs",
                "handoff scope differs")
        pin(pointer)
        for leaf in ("plan.json", "inventory.tsv", "confound-audit.json"):
            pin(d / leaf)
        for leaf in ("summary.json", "L1.tsv", "L2.tsv", "reward.tsv", "p01-reward.tsv"):
            pin(folder / leaf)
    dump(out / "external-evidence.json", recorded)
    return len(recorded)


def wait_for_archive(project, minutes):
    pointer = project / fr.DEST / "preservation.json"
    limit = time.monotonic() + 60 * minutes
    while not pointer.is_file():
        if time.monotonic() >= limit:
            raise TimeoutError("no preservation receipt; inspect freeze log")
        try:
            with fr.locks(project):
                require(pointer.is_file(), "writer stopped without a preservation receipt")
        except BlockingIOError:
            time.sleep(30)
    return sha(pointer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["verify", "dry-run", "dependencies"])
    parser.add_argument("--wait-minutes", type=int, default=0)
    parser.add_argument("--anchor", help="previously recorded SHA256 of preservation.json")
    parser.add_argument("--links", help="absolute path of the separate dependency scan receipt")
    args = parser.parse_args()
    project = safe(Path.cwd())
    dest = safe(project / fr.DEST)
    require(dest.is_dir() and (project / REPAIR_FILE).is_file(), "not the project root")
    out = dest / f"{args.mode}-{time.time_ns()}"
    out.mkdir()
    print("Report:", out, flush=True)
    if args.mode == "dependencies":
        start = now()
        result = dependencies(project)
        result.update(started=start, ended=now(), installation=fr.INSTALL_SHA)
        dump(out / "links.json", result)
        print("SCANNED", len(result["completed"]), "INCOMPLETE", len(result["incomplete"]),
              "REVIEW", len(result["review_paths"]), flush=True)
        return

    anchor = args.anchor or wait_for_archive(project, args.wait_minutes)
    require(len(anchor) == 64, "invalid archive anchor")
    print("Preservation SHA256:", anchor, flush=True)
    with fr.locks(project):
        plan = fr.installation(project)
        root = project / fr.COHORT
        by_dir = fr.groups(root, plan["cohort_tree"])
        for name in LOGS:
            log = project / "logs/records" / name
            store_copy(log, out / name, sha(log))
        for script in ("install_reviewed_repairs.py", "report_tedana_cohort_eras.py",
                       "promote_11935.py", "freeze_tedana.py", "audit_tedana_retirement.py",
                       "benchmark_tedana_cohort.py"):
            src = Path(__file__).resolve().parent / script
            store_copy(src, out / script, sha(src))
        repair_status = verify_repair(project, plan, out)
        print("Repair payloads:", repair_status, flush=True)
        archive = archive_check(project, dest, out, plan, by_dir, anchor)
        record = {"mode": args.mode, "installation": fr.INSTALL_SHA, "preservation": anchor,
                  "repair": repair_status, "archive": archive, "verified_at": now(),
                  "deletion_authorized": False, "image_contents_verified": False}
        record["evidence"] = {p.name: sha(p) for p in out.iterdir() if p.is_file()}
        dump(out / "verified.json", record)
        print("ARCHIVE AND REPAIR PAYLOADS VERIFIED", archive, flush=True)
        if args.mode == "verify":
            return
        before = activity(root)
        external = evidence(project, out)
        count = live_inventory(root, by_dir)
        require(count == fr.TOTAL, "incorrect original count")
        print("LIVE FILE INVENTORY VERIFIED", count, flush=True)
        if args.links:
            receipt = safe(args.links)
            require(receipt.parent.parent == dest and receipt.name == "links.json",
                    "invalid link report path")
            links = load(receipt)
            require(links["installation"] == fr.INSTALL_SHA, "different installation")
            store_copy(receipt, out / "links.json", sha(receipt))
        else:
            links = dependencies(project)
            dump(out / "links.json", links)
        after = activity(root)
        conditions = ["no independent backup verified", "lab retention and scope review required",
                      "image bytes not hashed; metadata only", "external consumers not exhaustive"]
        if repair_status["protected_changes"]:
            conditions.append("historical snapshot drift: review protected-drift.json")
        if links["review_paths"] or links["incomplete"] or set(links["completed"]) != set(TASKS):
            conditions.append("link/reference scan requires review")
        if any(x["visible_users_of_tree"] for x in (before, after)):
            conditions.append("visible active consumer")
        if any(x["inaccessible_processes"] for x in (before, after)):
            conditions.append("limited process visibility")
        dump(out / "dry-run.json", {"status": "HOLD", "deletion_authorized": False,
             "conditions": conditions, "original_files": count, "activity": [before, after],
             "external_evidence_count": external, "time": now(),
             "checksums": {n: sha(out / n) for n in ("verified.json", "external-evidence.json", "links.json")}})
        print("DRY RUN COMPLETE: HOLD. No deletion authorized.", conditions, flush=True)


REPAIR_FILE = fr.REPAIR / "installation.json"

if __name__ == "__main__":
    main()
