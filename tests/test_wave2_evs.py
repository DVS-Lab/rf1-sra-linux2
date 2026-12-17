import os
from pathlib import Path
import shutil
import sys

import nibabel as nib
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code"))
import prepare_wave2_evs as ev


def put(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def test_evs_must_be_finite_nonnegative_duration_and_in_scan(tmp_path):
    key = ("10001", "02", "doors", "1")
    folder = tmp_path / "derivatives/fsl/EVfiles/sub-10001/ses-02/doors"
    for name in ("decision", "win", "loss"):
        put(folder / f"run-1_{name}.txt", "1 2 1\n")
    events = put(tmp_path / "events.tsv", "trial_type\ndecision\nwin\nloss\n")
    assert len(ev.validate_evs(tmp_path, key, 10, events)) == 3
    put(folder / "run-1_decision-missed.txt", "4 1 1\n")
    with pytest.raises(ValueError, match="counts differ"):
        ev.validate_evs(tmp_path, key, 10, events)
    for row in ("1 0 nan", "2 -1 1", "1 2", "9 2 1", "-1 2 1"):
        put(folder / "run-1_decision-missed.txt", row + "\n")
        with pytest.raises(ValueError):
            ev.validate_evs(tmp_path, key, 10, events)


def test_installer_preserves_conflicting_file(tmp_path):
    existing = put(tmp_path / "out/run-1_win.txt", "old")
    with pytest.raises(ValueError):
        ev.install({existing: put(tmp_path / "staged", "new")})
    assert existing.read_text() == "old"


def make_batch(tmp_path, ugr_events):
    root = tmp_path / "rf1-sra-linux2"
    finish = root / "work/wave2-finish-test"
    specs = ["10001:2", "10002:2", "10003:1", "10004:2", "10005:2"]
    put(finish / "subjects.txt", "".join(f"{s[:5]}\n" for s in specs))
    put(root / "bids/participants.tsv", "participant_id\n" + "".join(f"sub-{s[:5]}\n" for s in specs))
    put(root / "code/task_availability_holds.tsv",
        "subject\tsession\ttask\trun\treason\n10001\t01\tugr\t1\tbaseline hold\n")
    rows = ["subject\tsession\ttask\trun\timaging_qc_outlier"]
    for spec in specs:
        sub = spec[:5]
        for task in ("doors", "socialdoors", "ugr"):
            for number in range(1, 1 + (int(spec[-1]) if task == "ugr" else 1)):
                rows.append(f"{sub}\t02\t{task}\t{number}\tTRUE")
                paths = ev.audit.input_paths(root, sub, "02", task, str(number))
                stem = paths["events"].name.removesuffix("_events.tsv")
                for echo in range(1, 5):
                    for part in ("mag", "phase"):
                        for ext in ("json", "nii.gz"):
                            put(paths["events"].parent / f"{stem}_echo-{echo}_part-{part}_bold.{ext}", "1")
                for path in (paths["bids_bold"], paths["bold"]):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    nib.save(nib.Nifti1Image(np.zeros((2, 2, 2, 100)), np.eye(4)), path)
                put(paths["bids_bold"].with_suffix("").with_suffix(".json"), '{"RepetitionTime":1}')
                put(paths["confounds"], "1 0\n" * 100)
                put(paths["events"], ugr_events if task == "ugr" else
                    "onset\tduration\ttrial_type\n1\t1\tdecision\n2\t1\twin\n"
                    "3\t1\tdecision\n4\t1\tloss\n5\t1\tdecision-missed\n")
    put(finish / "qc/run_qc.tsv", "\n".join(rows) + "\n")
    excluded = tmp_path / "excluded"
    excluded.mkdir()
    return root, finish, specs, excluded


def test_flags_not_exclusions_but_same_session_hold_stops(tmp_path):
    args = make_batch(tmp_path, "onset\tduration\ttrial_type\n1\t1\tpartner_cue\n")
    keys = ev.reviewed_runs(*args)
    assert len(keys) == 19 and ("10003", "02", "ugr", "2") not in keys
    put(args[0] / "qc/run_disposition.tsv",
        "subject\tsession\ttask\trun\tdecision\n10002\t02\tugr\t1\texclude\n")
    with pytest.raises(ValueError, match="disposition"):
        ev.reviewed_runs(*args)


def task_batch(tmp_path):
    """Optional sibling-repository integration test. Only synthetic inputs in tmp_path."""
    for task in ("ugr", "socdoors"):
        source = Path(os.environ.get(f"RF1_TEST_{task.upper()}", ROOT.parent / f"rf1-sra-{task}"))
        if not source.is_dir():
            pytest.skip(f"Sibling rf1-sra-{task} checkout unavailable")
        dest = tmp_path / f"rf1-sra-{task}"
        names = ["build_L1_manifest.py", "L1stats.sh", "l1_timing.py", "run_L1stats.sh", "run_gen3colfiles.sh",
                 "project_config.sh"]
        names += ["gen_model3_evs.py"] if task == "ugr" else ["gen3colfiles.sh", "BIDSto3col.sh"]
        (dest / "code").mkdir(parents=True)
        for name in names:
            shutil.copy(source / "code" / name, dest / "code")
        for path in (source / "templates").glob("L1_*_type-act.fsf"):
            (dest / "templates").mkdir(exist_ok=True)
            shutil.copy(path, dest / "templates")
        if task == "ugr":
            events = (source / "tests/fixtures/synthetic_ugr_events.tsv").read_text()
    return make_batch(tmp_path, events)


def test_real_task_scripts_19_dry_runs(tmp_path, capfd, monkeypatch):
    for name, value in (("fslnvols", 100), ("fslval", 1)):
        put(tmp_path / "bin" / name, f"#!/bin/sh\necho {value}\n").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ["PATH"])
    args = task_batch(tmp_path)
    ev.prepare(*args)
    assert capfd.readouterr().out.count("L1 plan\n") == 19
    files = list(tmp_path.glob("rf1-sra-*/derivatives/fsl/EVfiles/**/*.txt"))
    assert len(files) == 9 * 11 + 10 * 4
    before = {p: p.stat().st_mtime_ns for p in files}
    ev.prepare(*args)
    assert "139 identical reused" in capfd.readouterr().out
    assert before == {p: p.stat().st_mtime_ns for p in files}
    assert not list(tmp_path.rglob("*.feat"))
    files[0].write_text("conflict")
    with pytest.raises(ValueError, match="Conflicting existing EV"):
        ev.prepare(*args)
    assert files[0].read_text() == "conflict"
