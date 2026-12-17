#!/usr/bin/env python3
"""Review staged RF1 BOLD headers before installation. No image or exclusion edits."""
import argparse
import json
import math
from pathlib import Path
import re
import sys

import nibabel as nib


VOLUMES = {"ugr": 240, "trust": 280, "sharedreward": 255, "doors": 218, "socialdoors": 218}
ECHO_TIMES = (0.01380, 0.03154, 0.04928, 0.06702)
TR = 1.615
SLICES = 51
MULTIBAND = 3


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def check_run(func, stem, task):
    flags = set()
    reference = None
    for echo, te in enumerate(ECHO_TIMES, 1):
        base = func / f"{stem}_echo-{echo}_part-mag_bold"
        image = nib.load(base.with_suffix(".nii.gz"))
        meta = json.loads(base.with_suffix(".json").read_text())
        if len(image.shape) != 4 or not isinstance(meta, dict):
            raise ValueError(f"{base.name}: invalid BOLD or sidecar")
        tr = meta.get("RepetitionTime")
        image_tr = float(image.header.get_zooms()[3])
        if (not numeric(tr) or tr <= 0 or image_tr <= 0 or
                image.header.get_xyzt_units()[1] not in ("sec", "unknown") or
                not math.isclose(image_tr, tr, abs_tol=1e-5, rel_tol=0)):
            raise ValueError(f"{base.name}: invalid or conflicting NIfTI/JSON TR")
        if reference is None:
            reference = (image.shape, tr)
        shape, first_tr = reference
        if image.shape != shape or not math.isclose(first_tr, tr, abs_tol=1e-5, rel_tol=0):
            raise ValueError(f"{base.name}: shape or TR differs across echoes")
        if not math.isclose(tr, TR, abs_tol=1e-5):
            flags.add(f"TR={tr:g}s")
        if shape[2] != SLICES:
            flags.add(f"slices={shape[2]}")
        if shape[3] != VOLUMES[task]:
            flags.add(f"volumes={shape[3]} (expected {VOLUMES[task]})")
        if shape[:2] != (80, 80):
            flags.add(f"matrix={shape[0]}x{shape[1]}")
        if any(abs(float(z) - expected) > 1e-4
               for z, expected in zip(image.header.get_zooms(), (2.7, 2.7, 2.97))):
            flags.add("nonstandard voxel spacing")
        offsets = meta.get("SliceTiming")
        if not isinstance(offsets, list) or not offsets:
            flags.add("missing SliceTiming")
        elif (len(offsets) != shape[2] or
              not all(numeric(v) and 0 <= v < tr for v in offsets)):
            raise ValueError(f"{base.name}: SliceTiming conflicts with image slices or TR")
        else:
            groups = len(set(offsets))
            if groups != SLICES // MULTIBAND:
                flags.add(f"slice_groups={groups}")
        # XA sidecars can omit the MB field. Absence is not evidence for MB=1.
        mb = meta.get("MultibandAccelerationFactor")
        if mb is not None and mb != MULTIBAND:
            flags.add(f"multiband={mb:g}" if numeric(mb) else "invalid multiband factor")
        angle = meta.get("FlipAngle")
        if angle is not None and angle != 50:
            flags.add(f"flip_angle={angle:g}" if numeric(angle) else "invalid FlipAngle")
        actual_te = meta.get("EchoTime")
        if not numeric(actual_te) or not math.isclose(actual_te, te, abs_tol=1e-5):
            measured = f"{1000 * actual_te:g}ms" if numeric(actual_te) else "missing/invalid"
            flags.add(f"echo-{echo} unexpected EchoTime={measured}")
    return sorted(flags)


def check_session(session):
    func = session / "func"
    runs = {}
    for path in sorted(func.glob("*_echo-*_part-mag_bold.nii.gz")):
        stem = path.name.split("_echo-")[0]
        task = re.fullmatch(r"sub-\d+_ses-\d+_task-([a-z]+)_run-\d+", stem)
        if task and task[1] in VOLUMES:
            runs[stem] = task[1]
    flagged = 0
    for stem, task in runs.items():
        findings = check_run(func, stem, task)
        if findings:
            print(f"ACQUISITION REVIEW {stem}: " + "; ".join(findings))
            flagged += 1
    print(f"ACQUISITION SUMMARY: {len(runs)} run(s), {flagged} flagged; no exclusions made.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    args = parser.parse_args()
    try:
        if not args.session.is_dir():
            raise ValueError("BIDS session directory unavailable")
        check_session(args.session)
    except (OSError, ValueError, nib.filebasedimages.ImageFileError) as exc:
        sys.exit(f"ACQUISITION ERROR: {exc}")
