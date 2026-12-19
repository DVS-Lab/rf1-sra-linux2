"""Append-only preservation of the October cohort. No removal or in-place edits."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tarfile
import time
import uuid

COHORT = Path("derivatives/tedana-audit/cohort-pca-v1")
REPAIR = Path("work/reviewed-install-archive-v1")
DEST = Path("work/tedana-retirement-v1")
INSTALL_SHA = "69cce8ba5e283bc1f041a8ecf3f464b843d1b20415d354fae7c53fd730d2979b"
TOTAL = 1123131
IMAGES = 520723
BATCH = 48


def require(ok, message):
    if not ok:
        raise ValueError(message)


def safe(path):
    p = Path(path).absolute()
    require(".." not in p.parts and p.resolve() == p, f"unsafe path: {p}")
    return p


def regular(p):
    s = p.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, f"not single regular file: {p}")
    return s


def digest(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(block)
    return h.hexdigest()


def sha(p):
    regular(p)
    with p.open("rb") as f:
        return digest(f)


def dump(p, data):
    # Only new outputs. Preserve any interrupted attempt for review.
    with p.open("x") as f:
        json.dump(data, f, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def load(p):
    regular(p)
    return json.loads(p.read_bytes())


@contextmanager
def locks(project):
    # Never create, truncate or replace a production lock.
    with safe(project / ".reviewed-install.lock").open("rb") as repair, \
            safe(project / COHORT / ".cohort.lock").open("rb") as cohort:
        for f in (repair, cohort):
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(regular(Path(f.name)).st_ino == os.fstat(f.fileno()).st_ino, "lock replaced")
        yield


def installation(project):
    p = safe(project / REPAIR / "installation.json")
    regular(p)
    raw = p.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == INSTALL_SHA, "wrong repair receipt")
    obj = json.loads(raw)
    j = obj["plan"]
    require(obj["state"] == "installed" and j["project"] == str(project)
            and j["archive"] == str(project / REPAIR) and j["cohort"] == str(project / COHORT)
            and len(j["cohort_tree"]) == TOTAL, "wrong frozen cohort")
    return j


def image(name):
    return name.lower().endswith((".nii", ".nii.gz"))


def groups(root, tree):
    """One immutable unit per original method/run directory, including failures."""
    by_dir = defaultdict(dict)
    prefix = str(root) + "/"
    for name, stamp in tree.items():
        require(name.startswith(prefix), "unexpected cohort root")
        rel = name[len(prefix):]
        parts = rel.split("/")
        require(not {"", ".", ".."}.intersection(parts) and "\\" not in rel, "unsafe member")
        if len(parts) == 1:
            require(not image(rel), "unexpected root image")
            key = ""
        else:
            require(len(parts) in (4, 5) and parts[0] in ("benchmark", "failed-attempts"),
                    "unexpected cohort structure")
            key = "/".join(parts[:3])
        by_dir[key][rel] = stamp
    return by_dir


def chunks(by_dir):
    keys = sorted(by_dir)
    return {f"{i // BATCH:04d}": keys[i:i+BATCH] for i in range(0, len(keys), BATCH)}


def entries(root, key):
    """Nonrecursive for root; never traverse links into another tree."""
    def scan(p):
        with os.scandir(p) as it:
            for item in it:
                if item.is_dir(follow_symlinks=False):
                    if key:
                        yield from scan(Path(item.path))
                else:
                    yield Path(item.path)
    yield from scan(safe(root / key))


def check_layout(root, by_dir):
    # Include unknown or empty new job roots; metadata within jobs checked separately.
    expected = {""}
    for key in by_dir:
        if key:
            parts = key.split("/")
            expected.update("/".join(parts[:i]) for i in range(1, 4))
    found = {""}
    for key in sorted(expected):
        if key.count("/") == 2:
            continue
        for p in (root / key).iterdir():
            if stat.S_ISDIR(p.lstat().st_mode):
                found.add(str(p.relative_to(root)))
            else:
                require(not key and p.name in by_dir[""], "extra file/link above jobs")
    require(found == expected, "unexpected directory layout")


def matching(p, stamp):
    s = regular(p)
    require([s.st_size, s.st_mtime_ns] == stamp, f"frozen stamp changed: {p}")
    return s


def verify_tar(p, rows):
    expected = {k: v["sha256"] for k, v in rows.items() if not image(k)}
    regular(p)
    with tarfile.open(p, "r:") as tar:
        for member in tar:
            require(member.isfile() and member.name in expected, "unexpected or repeated member")
            require(digest(tar.extractfile(member)) == expected.pop(member.name),
                    f"archive digest mismatch: {member.name}")
    require(not expected, "missing archive members")


def check_rows(rows, keys, by_dir):
    expected = {n: stamp for k in keys for n, stamp in by_dir[k].items()}
    require(rows.keys() == expected.keys(), "incomplete inventory")
    for n, row in rows.items():
        require(row["stamp"] == expected[n] and row["action"] ==
                ("hold_image" if image(n) else "keep"), "manifest differs from frozen plan")
        require(image(n) == ("sha256" not in row), "unexpected digest coverage")


def snapshot(root, dest, by_dir, name, keys):
    import io
    folder = dest / name
    folder.mkdir(exist_ok=True)
    safe(folder)
    seal = folder / "complete.json"
    if seal.exists():
        record = load(seal)
        require(record["installation"] == INSTALL_SHA, "incorrect shard source")
        manifest, bundle = shard_paths(folder, record)
        rows = load(manifest)
        check_rows(rows, keys, by_dir)
        verify_tar(bundle, rows)
        return sha(seal)
    stem = uuid.uuid4().hex
    bundle, manifest = folder / (stem + ".tar"), folder / (stem + ".json")
    rows = {}
    with bundle.open("xb") as f:
        with tarfile.open(fileobj=f, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for key in keys:
                for path in entries(root, key):
                    rel = path.relative_to(root).as_posix()
                    stamp = by_dir[key].get(rel)
                    before = matching(path, stamp)
                    row = {"stamp": stamp, "allocated": before.st_blocks * 512,
                           "action": "hold_image" if image(rel) else "keep"}
                    if not image(rel):
                        content = path.read_bytes()
                        require(len(content) == before.st_size and
                                before.st_ino == matching(path, stamp).st_ino, "changed during read")
                        row["sha256"] = hashlib.sha256(content).hexdigest()
                        info = tarfile.TarInfo(rel)
                        info.size = len(content)
                        info.mtime = before.st_mtime_ns // 10**9
                        tar.addfile(info, io.BytesIO(content))
                    rows[rel] = row
        f.flush()
        os.fsync(f.fileno())
    check_rows(rows, keys, by_dir)
    verify_tar(bundle, rows)
    dump(manifest, rows)
    dump(seal, {"installation": INSTALL_SHA, "id": stem, "manifest_sha256": sha(manifest),
                "tar_sha256": sha(bundle), "files": len(rows)})
    return sha(seal)


def shard_paths(folder, record):
    name = record["id"]
    require(uuid.UUID(hex=name).hex == name, "unsafe bundle id")
    manifest, bundle = safe(folder / (name + ".json")), safe(folder / (name + ".tar"))
    require(sha(manifest) == record["manifest_sha256"] and sha(bundle) == record["tar_sha256"],
            "altered preservation shard")
    return manifest, bundle


def freeze(project, jobs):
    project = safe(project)
    root, dest = safe(project / COHORT), safe(project / DEST / "shards")
    with locks(project):
        plan = installation(project)
        by_dir = groups(root, plan["cohort_tree"])
        check_layout(root, by_dir)
        dest.mkdir(parents=True, exist_ok=True)
        require(shutil.disk_usage(dest).free > 160 * 2**30, "insufficient free space")
        parts = chunks(by_dir)
        print(f"FROZEN INPUT: {len(plan['cohort_tree'])} files; {len(parts)} shards")
        def save(k):
            return snapshot(root, dest, by_dir, k, parts[k])
        started = time.monotonic()
        records = {}
        with ThreadPoolExecutor(jobs) as pool:
            for k, value in zip(parts, pool.map(save, parts)):
                records[k] = value
                print(f"VERIFIED {k}: {len(records)}/{len(parts)} elapsed={time.monotonic()-started:.0f}s")
        result = {"installation": INSTALL_SHA, "shards": records, "images": "metadata only"}
        record = dest.parent / "preservation.json"
        if record.exists():
            require(load(record) == result, "preservation receipt mismatch")
        else:
            dump(record, result)
        print("PRESERVATION COMPLETE (image contents not read):", sha(record))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, choices=range(1, 13), default=6)
    args = parser.parse_args()
    freeze(Path.cwd(), args.jobs)
