"""Build a fresh per-subject index inside the fMRIPrep image before a Wave 2 run."""
import argparse
import json
from pathlib import Path
import re

from bids.layout import BIDSLayout
from bids.layout.index import BIDSLayoutIndexer
from niworkflows.utils.bids import collect_data


def require(ok, message):
    if not ok:
        raise ValueError(message)


def build_index(root, subject, database, filters):
    require(re.fullmatch(r"[0-9]{5}", subject), "Expected a five-digit subject ID")
    require(database.is_dir() and not any(database.iterdir()), "Use a new, empty database directory")
    require(not any("session" in q for q in filters.values()), "Do not override fMRIPrep sessions")
    # fMRIPrep passes both visits to collect_data. Restrict what is indexed,
    # rather than overriding that reserved session entity in a JSON filter.
    ignore = [
        "code", "stimuli", "sourcedata", "derivatives", "models", re.compile(r"^/?\."),
        re.compile(rf"^/?sub-(?!{subject}(?:/|_|$))"),
        re.compile(rf"^/?sub-{subject}/ses-01/(?!anat(?:/|$))"),
    ]
    BIDSLayout(str(root), database_path=database,
               indexer=BIDSLayoutIndexer(validate=False, ignore=ignore))
    # Reopen just as fMRIPrep will. Validate the selection, not merely the file.
    layout = BIDSLayout(str(root), database_path=database, reset_database=False)
    sessions = sorted(layout.get_sessions(subject=subject))
    require(layout.get_subjects() == [subject] and sessions == ["01", "02"],
            "Expected only the selected subject and both sessions")
    data, _ = collect_data(layout, subject, session_id=sessions, bids_filters=filters)
    baseline = root / f"sub-{subject}/ses-01/anat"
    visit = root / f"sub-{subject}/ses-02"
    func = visit / "func"
    anatomy = set(baseline.glob("*_T1w.nii.gz"))
    require(anatomy and anatomy <= set(map(Path, data["t1w"])), "Missing baseline T1w input")

    stems = {p.name.removesuffix("_echo-1_part-mag_bold.nii.gz")
             for p in func.glob("*_echo-1_part-mag_bold.nii.gz")}
    require(stems, "No ses-02 runs found")
    expected = {tuple(sorted(str(func / f"{stem}_echo-{e}_part-mag_bold.nii.gz")
                             for e in range(1, 5))) for stem in stems}
    actual = [tuple(sorted(run)) if isinstance(run, (list, tuple)) else (run,)
              for run in data["bold"]]
    require(len(actual) == len(expected) and set(actual) == expected,
            "BOLD selection is not exactly four magnitude echoes per ses-02 run")
    refs = {Path(p) for p in data["sbref"]}
    maps = {Path(p) for p in data["fmap"]}
    require(all(p.parent == func for p in refs) and all(p.parent == visit / "fmap" for p in maps),
            "Unexpected reference or fieldmap from another visit")
    for stem in stems:
        require(any(p.name.startswith(stem + "_") for p in refs), f"{stem}: missing SBRef")
        prefix = stem.replace("_task-", "_acq-")
        for kind in ("fieldmap", "magnitude"):
            require(visit / "fmap" / f"{prefix}_{kind}.nii.gz" in maps, f"{stem}: missing {kind}")
    print(f"INDEX PASSED sub-{subject}: {len(anatomy)} baseline T1w, {len(actual)} ses-02 runs, "
          "four magnitude echoes each, SBRefs and WarpKit fieldmaps; no ses-01 functional inputs.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("subject")
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    config = Path(__file__).with_name("fmriprep_config.json")
    build_index(Path("/base/bids"), args.subject, args.database, json.loads(config.read_text()))
