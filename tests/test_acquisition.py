import gzip
import json
from pathlib import Path
import sys

import nibabel as nib
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import check_acquisition as intake


def stage(session, task="ugr", slices=51, tr=1.615, volumes=240):
    func = session / "func"
    func.mkdir()
    paths = []
    for echo, te in enumerate((0.01380, 0.03154, 0.04928, 0.06702), 1):
        stem = func / f"sub-10000_ses-01_task-{task}_run-1_echo-{echo}_part-mag_bold"
        # Header-only files: this check must not read the voxel payload.
        header = nib.Nifti1Header()
        header.set_data_shape((80, 80, slices, volumes))
        header.set_zooms((2.7, 2.7, 2.97, tr))
        header["vox_offset"] = 352
        with gzip.open(stem.with_suffix(".nii.gz"), "wb") as stream:
            stream.write(header.binaryblock + bytes(4))
        path = stem.with_suffix(".json")
        path.write_text(json.dumps(dict(RepetitionTime=tr, EchoTime=te, FlipAngle=50,
                                        SliceTiming=[i * 0.095 for i in range(slices // 3)] * 3)))
        paths.append(path)
    return paths


@pytest.mark.parametrize("task,volumes", [("ugr", 240), ("trust", 280), ("sharedreward", 255),
                                          ("doors", 218), ("socialdoors", 218)])
def test_standard_even_without_explicit_mb(tmp_path, capsys, task, volumes):
    stage(tmp_path, task=task, volumes=volumes)
    intake.check_session(tmp_path)
    assert "1 run(s), 0 flagged" in capsys.readouterr().out


def test_changed_acquisition_is_one_review_not_an_exclusion(tmp_path, capsys):
    stage(tmp_path, slices=54, tr=1.710)
    intake.check_session(tmp_path)
    log = capsys.readouterr().out
    assert log.count("ACQUISITION REVIEW") == 1
    for finding in ("TR=1.71s", "slices=54", "slice_groups=18", "no exclusions made"):
        assert finding in log


def test_review_includes_non_timing_deviations(tmp_path, capsys):
    path = stage(tmp_path, volumes=220)[-1]
    data = json.loads(path.read_text())
    data.update(EchoTime=0.0675, MultibandAccelerationFactor=2, FlipAngle=55)
    path.write_text(json.dumps(data))
    intake.check_session(tmp_path)
    log = capsys.readouterr().out
    for finding in ("volumes=220", "echo-4 unexpected EchoTime", "multiband", "flip_angle=55"):
        assert finding in log


@pytest.mark.parametrize("field,value", [("RepetitionTime", 1.71), ("RepetitionTime", None),
                                          ("SliceTiming", [0] * 54), ("SliceTiming", [2] * 51)])
def test_conflicting_sidecar_stops_install(tmp_path, field, value):
    path = stage(tmp_path)[2]
    data = json.loads(path.read_text())
    data[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="echo-3"):
        intake.check_session(tmp_path)


def test_one_echo_disagrees_with_the_other_three(tmp_path):
    stage(tmp_path)
    alternate = tmp_path / "other"
    alternate.mkdir()
    path = stage(alternate, slices=54, tr=1.71)[-1]
    for suffix in (".json", ".nii.gz"):
        src = path.with_suffix(suffix)
        src.replace(tmp_path / "func" / src.name)
    with pytest.raises(ValueError, match="differs across echoes"):
        intake.check_session(tmp_path)
