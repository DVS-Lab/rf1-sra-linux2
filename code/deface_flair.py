"""Deface RF1 FLAIR on the native grid during conversion or in a private backfill."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

import nibabel as nib
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
BIDS = (ROOT / "bids").resolve()
STORE = (ROOT / "work").resolve() / "flair-deface"
SUB = r"sub-[0-9]{5}"
SES = r"ses-[0-9]{2}"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_file(path):
    require(
        path.resolve() == path and path.is_file(), f"Expected a regular file without symlinks: {path}"
    )


def check_grid(src, other):
    require(
        src.shape == other.shape and np.allclose(src.affine, other.affine, atol=1e-3, rtol=0),
        "image geometry changed",
    )


def native_output(source, mask, brain, dest):
    """Binarize the registered keep-mask. Never resample or rescale retained voxels."""
    src = nib.load(source)
    require(
        isinstance(src, nib.Nifti1Image)
        and len(src.shape) == 3
        and src.header.get_xyzt_units()[0] == "mm",
        "expected a 3D NIfTI-1 FLAIR in millimeters",
    )
    require(int(src.header["sform_code"]) or int(src.header["qform_code"]), "missing spatial transform")
    for img in (mask, brain):
        check_grid(src, img)
    raw = src.dataobj.get_unscaled().copy()
    keep = np.asarray(mask.dataobj)
    b = np.asarray(brain.dataobj)
    require(
        np.isfinite(raw).all()
        and np.isfinite(keep).all()
        and keep.min() >= -1e-4
        and keep.max() <= 1.0001,
        "invalid FLAIR or PyDeface mask",
    )
    voxel = abs(float(np.linalg.det(src.affine[:3, :3])))
    brain_ml = float(np.count_nonzero(b) * voxel / 1000)
    require(np.all((b == 0) | (b == 1)) and 500 <= brain_ml <= 2200, "implausible BET brain mask")
    cut = keep < 0.999
    slope, inter = src.dataobj.slope, src.dataobj.inter
    zero = -inter / slope
    require(
        np.asarray(zero).astype(raw.dtype).item() == zero,
        "zero cannot be represented in source scaling",
    )
    changed = cut & (raw != zero)
    count = int(changed.sum())
    overlap = int(np.count_nonzero(changed & (b > 0)))
    require(overlap == 0, f"would change {overlap} BET brain voxels")
    # Screen gross misregistration or a mask that only removed background.
    axes = nib.aff2axcodes(src.affine)
    anterior = axes.index("A" if "A" in axes else "P")
    direction = 1 if axes[anterior] == "A" else -1
    center = np.mean(np.nonzero(b)[anterior])
    front = np.nonzero(changed)[anterior]
    require(
        count > 0 and np.count_nonzero((front - center) * direction > 0) * voxel >= 1000,
        "little or no anterior signal removed",
    )
    raw[cut] = zero
    out = nib.Nifti1Image(raw, None, src.header.copy())
    out.header.set_slope_inter(slope, inter)
    nib.save(out, dest)
    saved = nib.load(dest)
    check_grid(src, saved)
    for key in (
        "dim",
        "pixdim",
        "sform_code",
        "qform_code",
        "srow_x",
        "srow_y",
        "srow_z",
        "quatern_b",
        "quatern_c",
        "quatern_d",
        "qoffset_x",
        "qoffset_y",
        "qoffset_z",
        "xyzt_units",
        "datatype",
    ):
        require(np.array_equal(saved.header[key], src.header[key]), f"header changed: {key}")
    require(
        (saved.dataobj.slope, saved.dataobj.inter) == (slope, inter)
        and np.array_equal(saved.dataobj.get_unscaled(), raw),
        "saved values changed",
    )
    return dict(removed_voxels=count, brain_ml=round(brain_ml, 2), brain_changes=overlap)


def render(src, dest, tmp):
    """Run tools on a private copy, including all PyDeface temporary files."""
    suffix = ".nii.gz" if src.name.endswith(".gz") else ".nii"
    scan = tmp / ("scan" + suffix)
    shutil.copyfile(src, scan)
    env = dict(os.environ, TMPDIR=str(tmp), FSLOUTPUTTYPE="NIFTI_GZ", NO_ET="1", NIPYPE_NO_ET="1")

    def run(*args):
        subprocess.run(args, cwd=tmp, env=env, check=True, stdout=subprocess.DEVNULL)

    # PyDeface 2.1 --nocleanup exports its registered mask beside the input.
    run(os.environ["PYDEFACE_CMD"], scan.name, "--outfile", "result.nii.gz", "--nocleanup")
    require(digest(src) == digest(scan), "source copy changed during defacing")
    img = nib.load(scan)
    result = nib.load(tmp / "result.nii.gz")
    check_grid(img, result)
    require(np.isfinite(np.asarray(result.dataobj)).all(), "non-finite PyDeface output")
    run("bet", scan.name, "brain", "-m", "-n", "-f", "0.4")
    return native_output(
        scan, nib.load(tmp / "scan_pydeface_mask.nii.gz"), nib.load(tmp / "brain_mask.nii.gz"), dest
    )


def private_store():
    STORE.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(
        STORE != BIDS
        and STORE.resolve() == STORE
        and STORE.stat().st_uid == os.getuid()
        and not STORE.stat().st_mode & 0o077
        and BIDS not in STORE.parents,
        "expected private, owner-only work/flair-deface outside BIDS",
    )


def images(visit):
    sub, ses = visit.parent.name, visit.name
    require(re.fullmatch(SUB, sub) and re.fullmatch(SES, ses), f"invalid visit: {visit}")
    anat = visit / "anat"
    require(anat.resolve() == anat, "refusing linked visit or anat directory")
    if not anat.exists():
        return
    for image in sorted(anat.iterdir()):
        if not image.name.endswith(("_FLAIR.nii.gz", "_FLAIR.nii")):
            continue
        require(
            re.fullmatch(rf"{sub}_{ses}(_[a-zA-Z0-9]+-[a-zA-Z0-9]+)*_FLAIR\.nii(\.gz)?", image.name),
            f"unexpected FLAIR filename: {image.name}",
        )
        check_file(image)
        yield image


def allowed(sub):
    root = Path(os.environ["SOURCEDATA_EXCLUSIONS_ROOT"])
    require(root.is_dir(), "source exclusion list unavailable")
    return not (root / ("Smith-SRA-" + sub[4:])).exists()


def inventory(args):
    require(BIDS.is_dir(), "BIDS root unavailable")
    for subject in sorted(BIDS.glob("sub-" + (args.subject or "*"))):
        if not re.fullmatch(SUB, subject.name):
            continue
        if not allowed(subject.name):
            print("Excluded", subject.name)
            continue
        require(
            subject.is_dir() and not subject.is_symlink(), f"invalid subject directory: {subject.name}"
        )
        for visit in sorted(subject.glob("ses-" + (args.session or "*"))):
            yield from images(visit)


def checked_copy(source, dest, expected, mode=0o600, *, replace_digest=None):
    """Replace one file only after verifying a copy on its destination filesystem."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    require(dest.resolve() == dest, "unexpected symlink in destination")
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".rf1-flair-") as td:
        tmp = Path(td) / "copy"
        shutil.copyfile(source, tmp)
        require(digest(tmp) == expected, "copy verification failed")
        tmp.chmod(mode)
        if replace_digest:
            check_file(dest)
            require(
                dest.stat().st_nlink == 1 and digest(dest) == replace_digest,
                "input changed during copy",
            )
        os.replace(tmp, dest)


def paths(rel):
    return STORE / "candidates" / rel, STORE / "receipts" / (str(rel) + ".json")


def process(src, mode):
    rel = src.relative_to(src.parents[3])
    candidate, receipt = paths(rel)
    check_file(src)
    before = digest(src)
    # Conversion can still abort later. Keep its receipt separate from the
    # backfill history for a previously installed session at the same path.
    marker = STORE / "converted" / before / (str(rel) + ".json")
    if marker.exists():
        check_file(marker)
        recorded = json.loads(marker.read_text())
        require(
            recorded["output"] == before and recorded["path"] == str(rel), "invalid conversion receipt"
        )
        return "already defaced"
    if receipt.exists() and mode != "conversion":
        check_file(receipt)
        info = json.loads(receipt.read_text())
        require(info["path"] == str(rel), "receipt path mismatch")
        if before == info["output"]:
            return "already defaced"
        if before == info["input"]:
            check_file(candidate)
            require(digest(candidate) == info["output"], "modified candidate")
            if mode != "install":
                return "ready"
            backup = STORE / "originals" / before / rel
            if not backup.exists():
                checked_copy(src, backup, before)
            check_file(backup)
            require(digest(backup) == before, "backup mismatch")
            require(allowed(rel.parts[0]), "now source-excluded")
            install(src, candidate, before, info["output"])
            return "installed"
        raise ValueError("source changed since staging, review before replacing")
    if mode == "preview":
        return "pending"
    require(mode != "install", "no matching staged candidate")
    with tempfile.TemporaryDirectory(dir=STORE) as td:
        tmp = Path(td)
        out = tmp / src.name
        info = render(src, out, tmp)
        after = digest(out)
        require(
            after != before and before == digest(src),
            "unchanged output or source changed while processing",
        )
        info.update(
            path=str(rel),
            input=before,
            output=after,
            method="pydeface --nocleanup, BET 0.4, keep >= 0.999",
        )
        log = tmp / "receipt.json"
        log.write_text(json.dumps(info, indent=2) + "\n")
        if mode == "conversion":
            install(src, out, before, after)
            receipt = STORE / "converted" / after / (str(rel) + ".json")
        else:
            checked_copy(out, candidate, after)
        checked_copy(log, receipt, digest(log))
        return "defaced in scratch" if mode == "conversion" else "staged"


def install(src, candidate, before, after):
    check_file(src)
    require(src.stat().st_nlink == 1 and digest(src) == before, "linked or changed input")
    checked_copy(candidate, src, after, stat.S_IMODE(src.stat().st_mode), replace_digest=before)
    require(digest(src) == after, "installed file failed verification")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", help="preview only (default)")
    group.add_argument(
        "--stage", action="store_true", help="prepare private candidates without editing BIDS"
    )
    group.add_argument(
        "--install",
        action="store_true",
        help="back up originals and replace BIDS from verified candidates",
    )
    group.add_argument("--conversion", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--subject", help="five-digit RF1 ID")
    parser.add_argument("--session", help="two-digit session")
    parser.add_argument("--jobs", type=int, default=1, help="parallel staging workers")
    args = parser.parse_args()
    mode = (
        "conversion"
        if args.conversion
        else "stage" if args.stage else "install" if args.install else "preview"
    )
    if args.subject is not None and not re.fullmatch("[0-9]{5}", args.subject):
        parser.error("expected five-digit subject")
    if args.session is not None and not re.fullmatch("[0-9]{2}", args.session):
        parser.error("expected two-digit session")
    if args.jobs < 1 or (args.jobs != 1 and mode != "stage"):
        parser.error("use --jobs N with --stage")
    if mode == "install":
        private_store()
        with (STORE.parent / ".wave2-intake.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Wave 2 intake or processing is active") from exc
            return run_batch(args, mode)
    return run_batch(args, mode)


def run_batch(args, mode):
    if args.conversion:
        visit = args.conversion.resolve()
        require(
            len(visit.parents) > 2
            and visit.parents[1].name == "bids"
            and visit.parents[2].name.startswith("prepdata-sub-")
            and BIDS not in visit.parents,
            "conversion requires prepdata scratch",
        )
        files = list(images(visit))
    else:
        files = list(inventory(args))
    print(f"FLAIR {mode}: {len(files)} image(s)", flush=True)
    if not files:
        return int(mode != "conversion" and bool(args.subject))
    if mode in ("stage", "conversion"):
        private_store()

    def worker(path):
        try:
            if mode == "preview":
                result = process(path, mode)
            else:
                with (STORE / (path.name + ".lock")).open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    result = process(path, mode)
            print(f"{path.name} {result}", flush=True)
            return result
        except Exception as exc:
            print(f"HOLD {path.name}: {exc}", file=sys.stderr, flush=True)
            return "held"

    # Avoid installing a partial cohort because the operator omitted --stage.
    if mode == "install":
        for path in files:
            require(
                process(path, "preview") in ("ready", "already defaced"), f"stage first: {path.name}"
            )
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        counts = Counter(pool.map(worker, files))
    print(dict(counts))
    return int(bool(counts["held"]))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"STOP: {exc}")
