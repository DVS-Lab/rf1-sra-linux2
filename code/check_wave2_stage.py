"""Check a new Wave 2 conversion in scratch, before installing the BIDS visit."""
import argparse
import json
from pathlib import Path

import audit_duplicate_task_series as series


def check_images(stage, subject, ugr_runs):
    prefix = f"sub-{subject}_ses-02"
    func = stage / "bids" / f"sub-{subject}" / "ses-02/func"
    runs = ["doors_run-1", "socialdoors_run-1"] + [
        f"ugr_run-{i}" for i in range(1, ugr_runs + 1)
    ]
    expected = {
        f"{prefix}_task-{run}_echo-{echo}_part-{part}_bold"
        for run in runs for echo in range(1, 5) for part in ("mag", "phase")
    }
    actual = {p.name.removesuffix(".nii.gz") for p in func.glob("*_bold.nii.gz")}
    if expected != actual:
        ugr = len(list(func.glob("*_task-ugr_run-*_echo-1_part-mag_bold.nii.gz")))
        raise ValueError(f"BOLD mismatch: expected {len(runs)} runs; "
                         f"UGR expected={ugr_runs} observed={ugr}; "
                         f"{len(expected - actual)} missing, {len(actual - expected)} extra echo/part files")
    for stem in sorted(expected):
        for suffix in (".nii.gz", ".json"):
            path = func / (stem + suffix)
            if not path.is_file() or not path.stat().st_size:
                raise ValueError(f"Missing or empty: {path.name}")


def check_stage(stage, subject, ugr_runs, source=None, behavior=None):
    check_images(stage, subject, ugr_runs)
    # An interrupted first UGR can leave a single full series that gets numbered 1.
    # Do not pair it with the first behavioral file without reviewing that restart.
    table = stage / f"bids/.heudiconv/{subject}/ses-02/info/dicominfo_ses-02.tsv"
    unusual = []
    for row in series.read_inventory(table):
        label = row.series_description.lower()
        if "sbref" not in label and "ugr" in label and row.dim4 != 960:
            unusual.append(row)
    if subject == "11203":
        if ugr_runs != 2 or not source or not behavior:
            raise ValueError("11203 requires two UGR runs and live source and behavior checks")
        from review_11203_wave2 import verify_stage
        verify_stage(stage, source, behavior, unusual)
    elif unusual:
        raise ValueError("Review staged task-series: nonstandard UGR series length (expected 960): "
                         + "; ".join(f"{series.ref(r.series_id)} {series.image_role(r)} dim4={r.dim4}"
                                     for r in unusual))
    report = stage / "wave2-series-check"
    if series.build(stage, report):
        raise ValueError("Staged acquisition inventory audit failed")
    summary = json.loads((report / "summary.json").read_text())
    if summary["inventories"] != 1 or summary["finding_rows"]:
        raise ValueError("Review staged task-series mappings before installation")
    print(f"PASS sub-{subject} ses-02: Doors, Social Doors, {ugr_runs} UGR; "
          "four magnitude and phase echoes per run; no unresolved series findings.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("subject")
    parser.add_argument("ugr_runs", type=int, choices=(1, 2))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--behavior", type=Path)
    args = parser.parse_args()
    try:
        check_stage(args.stage, args.subject, args.ugr_runs, args.source, args.behavior)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"STOP: {exc}\n")
