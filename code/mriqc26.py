"""MRIQC 26.1.1 inventory, participant/group runner and local IQM conversion.

The host needs only the Python standard library. Conversion runs in the same
MRIQC image as the workflow. Native metrics and metadata are never edited.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

VERSION = "26.1.1"
DIRECTORY = "mriqc-" + VERSION
MODALITIES = {"T1w": "anat", "FLAIR": "anat", "bold": "func", "dwi": "dwi"}
ROOT = Path(__file__).resolve().parent.parent


def selection():
    modes = os.getenv("RF1_MRIQC_MODALITIES", "T1w FLAIR bold dwi").split()
    if not modes or len(set(modes)) != len(modes) or set(modes) - MODALITIES.keys():
        raise ValueError("RF1_MRIQC_MODALITIES must list unique T1w, FLAIR, bold or dwi tokens")
    return modes


def paths(bids, sub, ses, mods):
    if not re.fullmatch(r"\d{5}", sub) or not re.fullmatch(r"\d{2}", ses):
        raise ValueError("Expected a five-digit subject and two-digit session")
    base = bids / f"sub-{sub}/ses-{ses}"
    for mod in mods:
        for img in sorted((base / MODALITIES[mod]).glob(f"sub-{sub}_ses-{ses}_*{mod}.nii*")):
            if not img.is_file() or not img.name.endswith((f"_{mod}.nii.gz", f"_{mod}.nii")):
                continue
            part = re.search("_part-([^_]+)_", img.name)
            if part and part[1] != "mag":
                continue
            yield mod, img


def products(img, bids, output):
    stem = output / img.relative_to(bids).parent / img.name.split(".nii")[0]
    return tuple(Path(str(stem) + ext) for ext in ("+iqms.parquet", "+iqms.json", ".json"))


def metadata(path, mod):
    info = json.loads(path.read_text())
    if not isinstance(info, dict) or info.get("mriqc_version") != VERSION:
        raise ValueError(f"Missing or incorrect MRIQC version in {path}")
    if str(info.get("modality", "")).lower() != mod.lower():
        raise ValueError(f"Incorrect modality in {path}")
    return info


def issues(bids, output, sub, ses, mods):
    files = list(paths(bids, sub, ses, mods))
    if not files:
        return [(bids / f"sub-{sub}/ses-{ses}", "no selected MRIQC inputs")]
    missing = []
    for mod, img in files:
        pq, side, flat = products(img, bids, output)
        try:
            for p in (pq, side, flat):
                if (
                    not p.is_file()
                    or not p.stat().st_size
                    or p.stat().st_mtime_ns < img.stat().st_mtime_ns
                ):
                    raise ValueError(f"missing, empty or older than input: {p.name}")
            metadata(side, mod)
            exported = metadata(flat, mod)
            if exported.get(
                "rf1_parquet_bytes"
            ) != pq.stat().st_size or flat.stat().st_mtime_ns < max(
                pq.stat().st_mtime_ns, side.stat().st_mtime_ns
            ):
                raise ValueError("IQM export is stale")
        except (OSError, ValueError) as exc:
            missing.append((flat, str(exc)))
    return missing


def export(bids, output, sub, ses, mods):
    import pandas as pd

    files = list(paths(bids, sub, ses, mods))
    if not files:
        raise ValueError("No matching MRIQC inputs for conversion")
    for mod, img in files:
        pq, side, flat = products(img, bids, output)
        metadata(side, mod)
        frame = pd.read_parquet(pq)
        if len(frame) != 1 or frame.empty or not frame.columns.is_unique:
            raise ValueError(f"Expected exactly one IQM row in {pq}")
        metrics = json.loads(frame.to_json(orient="records", double_precision=15))[0]
        if not any(isinstance(n, (float, int)) for n in metrics.values()):
            raise ValueError(f"No numeric metrics in {pq}")
        # Keep the versioned MRIQC files intact. Older RF1 readers use plain
        # <stem>.json and expect a flat metric dictionary. No BIDS metadata copied.
        for name, value in list(metrics.items()):
            # Nested dictionaries become dotted columns in the native Parquet.
            metrics.setdefault(name.replace(".", "_"), value)
        metrics.update(
            mriqc_version=VERSION,
            modality=mod,
            provenance={"version": VERSION},
            rf1_parquet_bytes=pq.stat().st_size,
        )
        if flat.is_symlink() or (
            flat.exists() and "rf1_parquet_bytes" not in json.loads(flat.read_text())
        ):
            raise ValueError(f"Refusing to overwrite an unrelated or linked JSON: {flat}")
        with tempfile.NamedTemporaryFile(mode="w", dir=pq.parent, delete=False) as tmp:
            json.dump(metrics, tmp, allow_nan=False, sort_keys=True)
            tmp.write("\n")
        os.replace(tmp.name, flat)
    print(f"Exported {len(files)} local IQM records.")


def run(args, root=ROOT):
    bids, out = root / "bids", root / "derivatives" / DIRECTORY
    group = args.action == "group"
    modes = selection()
    if not bids.is_dir():
        raise ValueError("Missing BIDS directory")
    if out.is_symlink() or out.resolve() == (root / "derivatives/mriqc").resolve():
        raise ValueError("Refusing linked or legacy MRIQC output")
    if not group:
        sub, ses = args.subject, args.session
        inputs = list(paths(bids, sub, ses, modes))
        visit = bids / f"sub-{sub}/ses-{ses}"
        if not visit.is_dir():
            if args.action == "check":
                raise ValueError(f"Missing BIDS session: {visit}")
            print(f"Skipping absent optional session {visit.name} of {visit.parent.name}")
            return 0
        if not inputs:
            if len(modes) == len(MODALITIES):
                raise ValueError(f"No MRIQC inputs in {visit}")
            print(f"Skipping {visit.name} with no selected modalities.")
            return 0
        modes = [m for m in modes if any(mod == m for mod, _ in inputs)]
        missing = issues(bids, out, sub, ses, modes)
        if args.action == "check" or not missing:
            for path, message in missing:
                print(f"CHECK FAILED {path}: {message}", file=sys.stderr)
            if not missing:
                print(f"Complete MRIQC {VERSION}: {len(inputs)} scans for sub-{sub} ses-{ses}")
            return int(bool(missing))

    image = os.environ.get("MRIQC_IMAGE", f"/ZPOOL/data/tools/{DIRECTORY}.sif")
    scratch = Path(os.environ["SCRATCH_ROOT"]) / os.environ["RF1_USER"] / DIRECTORY
    work = scratch / ("group" if group else f"sub-{sub}-ses-{ses}")
    os.environ["APPTAINERENV_TEMPLATEFLOW_HOME"] = "/opt/templateflow"
    binds = [
        "--cleanenv",
        "-B",
        f"{os.environ['TEMPLATEFLOW_HOME']}:/opt/templateflow",
        "-B",
        f"{bids}:/data:ro",
        "-B",
        f"{out}:/out",
        "-B",
        f"{work}:/scratch",
    ]
    cmd = ["apptainer", "run", *binds, image, "/data", "/out", "group" if group else "participant"]
    if not group:
        cmd += ["--participant-label", sub, "--session-id", ses]
    cmd += [
        "--modalities",
        *modes,
        "--no-sub",
        "--notrack",
        "--nprocs",
        os.environ["MRIQC_NPROCS"],
        "--omp-nthreads",
        os.environ["MRIQC_OMP_NTHREADS"],
        "--mem-gb",
        os.environ["MRIQC_MEM_GB"],
        "-w",
        "/scratch",
    ]
    print(shlex.join(cmd), flush=True)
    if args.dry_run:
        return 0
    if not Path(image).is_file():
        raise ValueError(
            f"Missing {image}. Pull docker://nipreps/mriqc:{VERSION} with apptainer first."
        )
    if group and not out.is_dir():
        raise ValueError("Run participant MRIQC first")
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, check=True)
    if not group:
        subprocess.run(
            [
                "apptainer",
                "exec",
                *binds,
                "-B",
                f"{Path(__file__).resolve()}:/rf1_export.py:ro",
                image,
                "python",
                "/rf1_export.py",
                "export",
                sub,
                ses,
                *modes,
            ],
            check=True,
        )
        pending = issues(bids, out, sub, ses, modes)
        if pending:
            raise ValueError(
                f"Incomplete MRIQC for {len(pending)} scans. First issue: {pending[0]}"
            )
    return 0


def review(root, subjects):
    """Make a new private worksheet. Never update a reviewer's ratings."""
    bids, out = root / "bids", root / "derivatives" / DIRECTORY
    if out.is_symlink() or not out.is_dir():
        raise ValueError("Missing versioned MRIQC directory")
    metrics = [
        "cjv",
        "cnr",
        "efc",
        "fber",
        "snr_total",
        "qi_1",
        "qi_2",
        "inu_range",
        "wm2max",
        "fwhm_avg",
    ]
    rows = []
    for sub in sorted(set(subjects)):
        for ses in ("01", "02"):
            if not (bids / f"sub-{sub}/ses-{ses}").is_dir():
                continue
            for mod in ("T1w", "FLAIR"):
                scans = list(paths(bids, sub, ses, [mod]))
                missing = dict(issues(bids, out, sub, ses, [mod]))
                if not scans:
                    rows.append(
                        [sub, ses, mod, "", "missing_input", *([""] * len(metrics)), "", ""]
                    )
                for _, img in scans:
                    _, _, flat = products(img, bids, out)
                    data = {} if flat in missing else metadata(flat, mod)
                    rows.append(
                        [
                            sub,
                            ses,
                            mod,
                            img.name,
                            "ready" if data else "check_outputs",
                            *(data.get(k, "") for k in metrics),
                            "",
                            "",
                        ]
                    )
    if not rows:
        raise ValueError("No selected visits")
    with tempfile.NamedTemporaryFile(
        mode="w", prefix="structural-review-", suffix=".tsv", dir=out, delete=False, newline=""
    ) as stream:
        tsv = csv.writer(stream, delimiter="\t", lineterminator="\n")
        tsv.writerow(
            [
                "subject",
                "session",
                "modality",
                "scan",
                "iqm_status",
                *metrics,
                "visual_qc",
                "reason",
            ]
        )
        tsv.writerows(rows)
    return Path(stream.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["participant", "check", "group", "export", "review"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("subject", nargs="?")
    parser.add_argument("session", nargs="?")
    parser.add_argument("modalities", nargs="*")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "review":
            print(review(ROOT, [line.strip() for line in sys.stdin if line.strip()]))
            return 0
        if args.action != "group" and not (args.subject and args.session):
            parser.error("Expected SUBJECT SESSION")
        if args.action == "export":
            export(Path("/data"), Path("/out"), args.subject, args.session, args.modalities)
            return 0
        if args.modalities or (args.action == "group" and args.subject):
            parser.error("Unexpected extra arguments")
        return run(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"MRIQC failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
