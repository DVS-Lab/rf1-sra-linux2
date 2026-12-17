#!/usr/bin/env python3
"""Verify the case-variant 11128 visit against its four independent scanner triggers."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

from run_reviewed_source_repairs import timing_matches, require, RepairError
from source_layout import primary_source_dir


def triggers(behavior, *, subject="11128", stimulus="B3"):
    doors = behavior / "Scan-Social_Doors/data" / subject
    ugr = behavior / "Scan-Lets_Make_A_Deal/logs" / subject
    result = []
    for base, task, suffix, run in [
        (doors, "socialReward", f"doors{stimulus}", 1), (doors, "socialReward", f"faces{stimulus}", 1),
        (ugr, "ultimatum", "run-01", 1), (ugr, "ultimatum", "run-02", 2),
    ]:
        path = base / f"sub-{subject}_ses-02_task-{task}_{suffix}_desc-runtiming.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        completed = [r for r in rows if r.get("RunStatus") == "completed"]
        require(len(completed) == 1, f"{suffix}: expected one completed behavioral attempt")
        row = completed[0]
        require((row["Subject"], row["Session"], row["TaskName"], row["Run"])
                == (subject, "02", task, run), f"{suffix}: behavioral identity mismatch")
        trigger = datetime.fromisoformat(row["ScannerTriggerReceivedDateTime"])
        require(trigger.utcoffset() is not None, f"{suffix}: missing trigger timezone")
        result.append(trigger.replace(tzinfo=None).isoformat())
    return result


def acquisitions(source, read):
    scans = primary_source_dir(source, "11128", "02") / "scans"
    require(scans.is_dir() and not scans.is_symlink(), "Expected nested 11128 scans directory")
    studies, rows = set(), []
    for directory in sorted(scans.iterdir()):
        files = sorted(directory.glob("*/DICOM/files/*.dcm"))
        if not files:
            continue
        ds = read(files[0], stop_before_pixels=True, specific_tags=[
            "StudyInstanceUID", "PatientID", "SeriesNumber", "SeriesDescription",
            "SeriesDate", "SeriesTime", "ImageType"])
        studies.add(str(ds.StudyInstanceUID))
        # Some exports have opaque IDs. Reject explicit conflicting RF1 registrations.
        label = str(getattr(ds, "PatientID", "")).strip()
        match = re.fullmatch(r"(?:Smith-SRA-)?(\d{5})(?:-(\d+))?", label, re.I)
        if match:
            require(match[1] == "11128" and match[2] in (None, "2", "02"),
                    "Conflicting scanner registration")
        desc = str(getattr(ds, "SeriesDescription", ""))
        if "SBRef" in desc or "_Pha" in desc or "P" in getattr(ds, "ImageType", []):
            continue
        task = next((name for token, name in (("SocialDoors_doors", "doors"),
                    ("SocialDoors_face", "socialdoors"), ("UGR", "ugr")) if token in desc), None)
        if not task:
            continue
        require(len(files) == (960 if task == "ugr" else 872), f"{task}: unexpected DICOM count")
        stamp = str(ds.SeriesDate) + str(ds.SeriesTime)
        start = datetime.strptime(stamp, "%Y%m%d%H%M%S.%f" if "." in stamp else "%Y%m%d%H%M%S")
        rows.append(dict(task=task, series=int(ds.SeriesNumber), time=start.isoformat()))
    require(len(studies) == 1 and all(studies), "Missing or conflicting scanner study")
    require(len(rows) == len({r["series"] for r in rows}) == 4, "Expected four distinct BOLD series")
    return rows


def verify(source, behavior, read, stage=None):
    matches = timing_matches(acquisitions(source, read), triggers(behavior))
    require(len(matches) == 1, "No unique four-run match within the 5 s cross-clock tolerance")
    numbers = matches[0]["series"]
    print("11128 TIMING PASSED: one study; four completed triggers match Doors, Faces, UGR1, UGR2;"
          f" series={numbers}")
    if stage:
        func = stage / "bids/sub-11128/ses-02/func"
        for task, number in zip(("doors_run-1", "socialdoors_run-1", "ugr_run-1", "ugr_run-2"), numbers):
            prefix = f"sub-11128_ses-02_task-{task}"
            for echo in range(1, 5):
                for part, offset in (("mag", 0), ("phase", 1)):
                    path = func / f"{prefix}_echo-{echo}_part-{part}_bold.json"
                    require(int(json.loads(path.read_text())["SeriesNumber"]) == number + offset,
                            f"{task}: staged {part} echo {echo} series mismatch")
            refs = list(func.glob(prefix + "*_sbref.json"))
            require(refs and all(int(json.loads(p.read_text())["SeriesNumber"]) == number - 2 for p in refs),
                    f"{task}: reference series mismatch")
        print("11128 MAPPING PASSED: staged magnitude, phase and SBRef series verified")


if __name__ == "__main__":
    import pydicom
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("behavior", type=Path)
    parser.add_argument("--stage", type=Path)
    args = parser.parse_args()
    try:
        verify(args.source, args.behavior, pydicom.dcmread, args.stage)
    except RepairError as exc:
        sys.exit(f"STOP: 11128 {exc}")
    except Exception as exc:
        sys.exit(f"STOP: 11128 source verification failed ({type(exc).__name__}); inspect inputs privately")
