#!/usr/bin/env python3
"""Read-only source and scratch mapping checks for the 11203 ses-02 UGR hold."""
from collections import Counter
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import warnings

from audit_duplicate_task_series import image_role
from audit_socdoors_sources import TAGS, collect_headers, hint, numeric
from convert_behavior import convert_source, resolve_sources
from participants import exclusions
from run_reviewed_source_repairs import RepairError, require, timing_matches
from source_layout import primary_source_dir
from verify_11128 import triggers

SUB = "11203"
TASKS = ("doors", "socialdoors", "ugr")
HEADER = (*TAGS, "PatientID", "SeriesDate", "SeriesTime")
GROUPS = ("SharedFunctionalGroupsSequence", "PerFrameFunctionalGroupsSequence")
# Run order here is the order returned by verify_11128.triggers, not acquisition order.
RUNS = (("doors", 1, 25, 218), ("socialdoors", 1, 21, 218),
        ("ugr", 1, 13, 240), ("ugr", 2, 17, 240))


def read_header(path):
    """XA enhanced MR can put the image component, TE and TR inside functional groups."""
    import pydicom

    with warnings.catch_warnings(record=True) as caught:
        ds = pydicom.dcmread(path, stop_before_pixels=True, specific_tags=[
            *HEADER, *GROUPS, "ComplexImageComponent", "FrameType", "EffectiveEchoTime"])
        row = {k: str(getattr(ds, k, "")) for k in HEADER}
        if not all(row[k] for k in ("StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID")):
            raise ValueError("DICOM identity missing")
        if hint(row["SeriesDescription"] + " " + row["ProtocolName"]) not in TASKS:
            row["ImageType"] = []
            return row, len(caught)
        sources = [ds]
        for name in GROUPS:
            for group in getattr(ds, name, []):
                sources.append(group)
                for seq in ("MRImageFrameTypeSequence", "MREchoSequence",
                            "MRTimingAndRelatedParametersSequence"):
                    sources.extend(getattr(group, seq, []))
        tokens = set()
        times, trs = set(), set()
        for item in sources:
            for key in ("ImageType", "FrameType", "ComplexImageComponent"):
                parts = getattr(item, key, [])
                for value in ([parts] if isinstance(parts, str) else parts):
                    tokens.add({"MAGNITUDE": "M", "PHASE": "P"}.get(value, value))
            for key, values in (("EchoTime", times), ("EffectiveEchoTime", times),
                                ("RepetitionTime", trs)):
                val = getattr(item, key, None)
                if val is not None and val != "":
                    values.add(round(float(val), 5))
        row["ImageType"] = sorted(tokens)
        if len(times) > 1 or len(trs) > 1:
            raise ValueError("Conflicting time values within instance")
        if trs:
            row["RepetitionTime"] = str(trs.pop())
        if times:
            row["EchoTime"] = str(times.pop())
            if not row["EchoNumbers"]:
                row["EchoNumbers"] = "te:" + row["EchoTime"]
    return row, len(caught)


def echo_counts(group):
    counts = group["echoes"]
    # Do not silently turn three TEs, or a mixture of numbered/unnumbered
    # images, into four complete echoes.
    if len(counts) == 4 and all(k.startswith("te:") for k in counts):
        keys = sorted(counts, key=lambda k: float(k[3:]))
        return Counter({str(i): counts[k] for i, k in enumerate(keys, 1)})
    return counts


def single(fields, key):
    values = fields[key]
    return next(iter(values)) if len(values) == 1 else ""


def summarize(groups, errors):
    print(f"Source series: {len(groups)}; unreadable/conflicting files: {len(errors)}")
    studies, inventory, candidates, problems = set(), {}, [], set()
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
        if not number.isdigit() or int(number) in inventory:
            problems.add("missing or repeated task series number")
        role = image_role(SimpleNamespace(series_description=desc, image_type=fields["ImageType"]))
        ref = "sbref" in desc.lower()
        kind = ("sbref-" if ref else "") + role
        counts = echo_counts(group)
        echoes = [counts[str(i)] for i in range(1, 5)]
        total = sum(counts.values())
        tr = numeric(single(fields, "RepetitionTime"))
        print(f"{numeric(number)} | {task} | {kind} | {total} | {'/'.join(map(str, echoes))} | "
              f"{total - sum(echoes)} | {group['duplicates']} | {tr}")
        if group["duplicates"]:
            problems.add("duplicate task instances")
        if role not in ("mag", "phase") or len(fields["SeriesDescription"]) != 1:
            problems.add("ambiguous task image role or label")
        if number.isdigit():
            inventory[int(number)] = (task, kind, counts, fields)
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
    return candidates, problems, inventory


def review(source, behavior, reader=read_header):
    scans = primary_source_dir(source, SUB, "02") / "scans"
    require(scans.is_dir() and not scans.is_symlink(), "Expected nested Wave 2 scans directory")
    paths = sorted(scans.glob("*/*/DICOM/files/*.dcm"))
    require(paths, "No DICOMs found")
    print(f"Reading {len(paths)} headers for 11203 ses-02, without image pixels.", flush=True)
    groups, errors = collect_headers(paths, reader)
    candidates, problems, inventory = summarize(groups, errors)
    if problems:
        print("Incomplete evidence; any timing matches are provisional:", "; ".join(sorted(problems)))
    times = triggers(behavior, subject=SUB, stimulus="A3")
    print("Four completed behavioral triggers. Match order: Doors, Faces, UGR1, UGR2.")
    anchor = datetime.fromisoformat(times[2])
    deltas = [(datetime.fromisoformat(t) - anchor).total_seconds() for t in times]
    print("Relative triggers (s from UGR1):", [round(t, 3) for t in deltas])
    starts = {row["series"]: datetime.fromisoformat(row["time"]) for row in candidates}
    if 13 in starts:
        print("Relative starts (s from series 13):",
              {n: round((starts[n] - starts[13]).total_seconds(), 3) for n in sorted(starts)})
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
    return inventory, matches[0]["series"]


def verify_inventory(inventory, numbers, unusual):
    """Only allow the short pair from the reviewed December 17 inventory."""
    require(numbers == [n for _, _, n, _ in RUNS], "Completed triggers do not select 25/21/13/17")
    require(set(inventory) == set(range(7, 27)), "Source task series differ from reviewed 7-26")
    for task, _, number, volumes in (*RUNS, ("ugr", 0, 9, 31)):
        for offset, kind in ((-2, "sbref-mag"), (-1, "sbref-phase"), (0, "mag"), (1, "phase")):
            label, role, counts, _ = inventory[number + offset]
            n = 1 if offset < 0 else volumes
            require((label, role) == (task, kind)
                    and counts == Counter({str(i): n for i in range(1, 5)}),
                    f"Series {number + offset} must be {task} {kind}, {n} per echo")
    short = Counter((r.series_id.split("-")[0], r.dim4) for r in unusual)
    require(short == Counter({("9", 124): 1, ("10", 124): 1}),
            "Expected only short UGR series 9 and 10 in scratch")
    print("11203 SOURCE PASSED: 9/10 have 31 instances per echo; omitting 7-10, not relabeling.")


def verify_behavior(behavior):
    for task in TASKS:
        ugr = task == "ugr"
        runs = [1, 2] if ugr else [1]
        sources = resolve_sources(behavior, SUB, "02", task, runs)
        for run in runs:
            src = sources[run]
            stimulus = "faces" if task == "socialdoors" else "doors"
            suffix = (f"ultimatum_run-{run - 1}_raw.csv" if ugr
                      else f"socialReward_{stimulus}A3_events.tsv")
            require(src.status == "available" and src.path and
                    src.path.name == f"sub-{SUB}_ses-02_task-{suffix}",
                    f"Unexpected behavioral source for {task} run {run}")
            converted = convert_source(task, src.path)
            require(converted.trial_count == (48 if ugr else 40) and not converted.review_issues,
                    f"Review behavioral trials for {task} run {run}")
    print("11203 BEHAVIOR PASSED: UGR raw 0/1 -> BIDS 1/2 (48 each); Faces/Doors A3 (40 each).")


def verify_images(stage, inventory):
    import nibabel as nib

    func = stage / "bids/sub-11203/ses-02/func"
    for task, run, number, volumes in RUNS:
        stem = f"sub-11203_ses-02_task-{task}_run-{run}"
        refs = list(func.glob(stem + "_*sbref.json"))
        require(refs and {p.with_suffix(".nii.gz") for p in refs} == set(func.glob(stem + "_*sbref.nii.gz"))
                and all(json.loads(p.read_text()).get("SeriesNumber") == number - 2 and
                        p.with_suffix(".nii.gz").stat().st_size for p in refs),
                f"{task} run {run}: expected SBRef {number - 2}")
        shape = None
        mag_times = None
        for part, series in (("mag", number), ("phase", number + 1)):
            fields = inventory[series][3]
            times = sorted({float(v) for v in fields["EchoTime"]})
            require(len(times) == 4 and times[0] > 0, f"Series {series}: need four distinct echo times")
            if mag_times is None:
                mag_times = times
            require(times == mag_times, f"Series {series}: magnitude/phase echo times differ")
            for echo, te in enumerate(times, 1):
                path = func / f"{stem}_echo-{echo}_part-{part}_bold.json"
                meta = json.loads(path.read_text())
                image = nib.load(path.with_suffix(".nii.gz"))
                if shape is None:
                    shape = image.shape
                require(meta.get("SeriesNumber") == series and len(shape) == 4 and
                        image.shape == shape and shape[3] == volumes and
                        math.isclose(meta.get("EchoTime", 0) * 1000, te, abs_tol=0.01) and
                        math.isclose(meta.get("RepetitionTime", 0), 1.615, abs_tol=1e-5) and
                        math.isclose(image.header.get_zooms()[3], 1.615, abs_tol=1e-5) and
                        all(math.isclose(float(tr), 1615, abs_tol=0.01) for tr in fields["RepetitionTime"]),
                        f"{task} run {run} {part} echo {echo}: verify series {series}, TE/TR and volumes")
        print(f"11203 MAPPING PASSED: {task} run {run}: {number}/{number + 1}, "
              f"SBRef {number - 2}, {volumes} volumes x 4 echoes")


def verify_stage(stage, source, behavior, unusual):
    try:
        inventory, numbers = review(source, behavior)
        verify_inventory(inventory, numbers, unusual)
        verify_behavior(behavior)
        verify_images(stage, inventory)
    except RepairError as exc:
        raise ValueError(f"11203 {exc}") from exc
    except Exception as exc:
        raise ValueError(f"11203 {type(exc).__name__} during source/stage check; inspect privately") from exc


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
