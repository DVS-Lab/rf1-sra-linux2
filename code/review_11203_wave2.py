#!/usr/bin/env python3
"""Read-only review of the 11203 ses-02 UGR length hold; never install or relabel."""
from datetime import datetime
from functools import partial
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from audit_duplicate_task_series import image_role
from audit_socdoors_sources import TAGS, collect_headers, hint, numeric, read_header
from participants import exclusions
from run_reviewed_source_repairs import RepairError, require, timing_matches
from source_layout import primary_source_dir
from verify_11128 import triggers

SUB = "11203"
TASKS = ("doors", "socialdoors", "ugr")
READER = partial(read_header, tags=(*TAGS, "PatientID", "SeriesDate", "SeriesTime"))


def single(fields, key):
    values = fields[key]
    return next(iter(values)) if len(values) == 1 else ""


def summarize(groups, errors):
    print(f"Source series: {len(groups)}; unreadable/conflicting files: {len(errors)}")
    studies, numbers, candidates, problems = set(), set(), [], set()
    print("series | task | kind | unique instances | echo 1/2/3/4 | other echo | copies | TR ms")
    for group in groups:
        fields = group["fields"]
        studies.update(fields["StudyInstanceUID"])
        for value in fields["PatientID"]:
            match = re.fullmatch(r"(?:Smith-SRA-)?(\d{5})(?:-(\d+))?", value.strip(), re.I)
            if match and (match[1] != SUB or match[2] not in (None, "02", "2")):
                problems.add("conflicting scanner registration")
        desc = " ".join(fields["SeriesDescription"])
        task = hint(desc + " " + " ".join(fields["ProtocolName"]))
        if task not in TASKS:
            continue
        number = single(fields, "SeriesNumber")
        if not number.isdigit() or number in numbers:
            problems.add("missing or repeated task series number")
        numbers.add(number)
        role = image_role(SimpleNamespace(series_description=desc, image_type=fields["ImageType"]))
        ref = "sbref" in desc.lower()
        kind = ("sbref-" if ref else "") + role
        counts = group["echoes"]
        echoes = [counts[str(i)] for i in range(1, 5)]
        total = sum(counts.values())
        tr = numeric(single(fields, "RepetitionTime"))
        print(f"{numeric(number)} | {task} | {kind} | {total} | {'/'.join(map(str, echoes))} | "
              f"{total - sum(echoes)} | {group['duplicates']} | {tr}")
        if group["duplicates"]:
            problems.add("duplicate task instances")
        if role not in ("mag", "phase") or len(fields["SeriesDescription"]) != 1:
            problems.add("ambiguous task image role or label")
        if ref or role != "mag" or not number.isdigit():
            continue
        stamp = single(fields, "SeriesDate") + single(fields, "SeriesTime")
        try:
            start = datetime.strptime(stamp, "%Y%m%d%H%M%S.%f" if "." in stamp else "%Y%m%d%H%M%S")
        except ValueError:
            problems.add("missing or inconsistent task series time")
            continue
        expected = 240 if task == "ugr" else 218
        candidates.append(dict(task=task, series=int(number), time=start.isoformat(),
                               nominal=echoes == [expected] * 4 and total == expected * 4))
    print("Counts refer to unique DICOM instances, not verified NIfTI volumes.")
    if len(studies) != 1 or not all(studies):
        problems.add("missing or multiple scanner studies")
    if errors:
        problems.add("incomplete header inventory")
    return candidates, problems


def review(source, behavior, reader=READER):
    scans = primary_source_dir(source, SUB, "02") / "scans"
    require(scans.is_dir() and not scans.is_symlink(), "Expected nested Wave 2 scans directory")
    paths = sorted(scans.glob("*/*/DICOM/files/*.dcm"))
    require(paths, "No DICOMs found")
    print(f"Reading {len(paths)} headers for 11203 ses-02, without image pixels.", flush=True)
    candidates, problems = summarize(*collect_headers(paths, reader))
    if problems:
        print("Incomplete evidence; any timing matches are provisional:", "; ".join(sorted(problems)))
    times = triggers(behavior, subject=SUB, stimulus="A3")
    print("Four completed behavioral triggers. Match order: Doors, Faces, UGR1, UGR2.")
    # Test all starts first: filtering short attempts up front could hide a competing match.
    matches = timing_matches(candidates, times)
    nominal = [r for r in candidates if r["nominal"]]
    full = timing_matches(nominal, times)
    print(f"Timing matches within 5 s relative tolerance: all={len(matches)}, "
          f"nominal echo counts only={len(full)}")
    for match in matches[:10]:
        spread = max(match["offset_seconds"]) - min(match["offset_seconds"])
        print(f"Candidate series: {match['series']}; offset spread {spread:.3f} s")
    require(not problems, "Review header findings before interpreting timing")
    require(len(matches) == len(full) == 1, "No unique nominal timing match across all starts")
    require(len(nominal) == 4, "Additional nominal-length magnitude series require review")
    print("Other magnitude series:", sorted(r["series"] for r in candidates if not r["nominal"]))
    print("TIMING ONLY: unique candidate. Phase, references and staged mapping still require review.")


def main():
    source = Path(os.environ.get("SOURCEDATA_ROOT", "/ZPOOL/data/sourcedata/sourcedata/rf1-sra"))
    excluded = Path(os.environ.get("SOURCEDATA_EXCLUSIONS_ROOT", str(source) + "-exclusions"))
    behavior = Path(os.environ.get("BEHAVIOR_ROOT", "/ZPOOL/data/projects/rf1-sra/stimuli"))
    print("Read-only diagnostic; intake remains on hold. No conversion, processing or exclusion changes.")
    try:
        require(excluded.is_dir() and f"sub-{SUB}" not in exclusions(excluded), "Check source exclusions")
        review(source, behavior)
    except RepairError as exc:
        print(f"REVIEW REQUIRED: {exc}")
        return 1
    except Exception as exc:
        print(f"REVIEW REQUIRED: {type(exc).__name__}; inspect sources privately.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
