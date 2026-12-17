"""Exercise the 11203 hold without needing source images."""
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import review_11203_wave2 as review
import check_wave2_stage
from audit_socdoors_sources import collect_headers


def behavior(root):
    for label, run, time in (("doorsA3", 1, "12:30"), ("facesA3", 1, "12:20"),
                             ("run-01", 1, "12:00"), ("run-02", 2, "12:10")):
        ugr = label.startswith("run")
        folder = "Scan-Lets_Make_A_Deal/logs" if ugr else "Scan-Social_Doors/data"
        task = "ultimatum" if ugr else "socialReward"
        path = root / folder / "11203" / f"sub-11203_ses-02_task-{task}_{label}_desc-runtiming.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(Subject="11203", Session="02", Run=run, RunStatus="completed",
                                        TaskName=task, ScannerTriggerReceivedDateTime=f"2001-01-01T{time}:03+00:00")) + "\n")


def inventory(short_start="120500", missing=False, duplicate=False):
    rows = []
    for label, start, n, count in (("UGR", "120000", 4, 240), ("UGR", short_start, 8, 5),
                                   ("UGR", "121000", 12, 240), ("SocialDoors_face", "122000", 16, 218),
                                   ("SocialDoors_doors", "123000", 20, 218), ("UGR_SBRef", "115935", 2, 1),
                                   ("UGR_Pha", "120000", 5, 240)):
        for i in range(4 * count):
            if missing and n == 4 and i == 1:
                continue
            rows.append(dict(StudyInstanceUID="private-study", PatientID="Smith-SRA-11203-2",
                             SeriesInstanceUID=f"private-{n}", SOPInstanceUID=f"private-{n}-{i}",
                             SeriesNumber=str(n), SeriesDate="20010101", SeriesTime=start,
                             SeriesDescription=label + "_PRIVATE", ProtocolName=label, RepetitionTime="1615",
                             NumberOfFrames="", TemporalPositionIdentifier="", EchoNumbers=str(i % 4 + 1),
                             ImageType=["P" if "_Pha" in label else "M"]))
    if duplicate:
        rows.append(rows[0])
    return collect_headers(rows, lambda row: (row, 0))


def run(root, **kwargs):
    behavior(root)
    scans = review.primary_source_dir(root, "11203", "02") / "scans"
    path = scans / "1/x/DICOM/files/test.dcm"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"unchanged")
    with patch.object(review, "collect_headers", return_value=inventory(**kwargs)):
        review.review(root, root)
    assert path.read_bytes() == b"unchanged"


def test_unique_trigger_match_with_short_extra(tmp_path, capsys):
    run(tmp_path)
    log = capsys.readouterr().out
    assert "Candidate series: [20, 16, 4, 12]" in log
    assert "Other magnitude series: [8]" in log
    assert "8 | ugr | mag | 20 | 5/5/5/5" in log
    assert "TIMING ONLY" in log
    for secret in ("private", "PRIVATE", "2001", "120500", "Smith-SRA", str(tmp_path)):
        assert secret not in log


@pytest.mark.parametrize("case, expected", [
    ({"short_start": "120002"}, "all=2, nominal echo counts only=1"),
    ({"missing": True}, "all=1, nominal echo counts only=0"),
    ({"duplicate": True}, "duplicate task instances"),
])
def test_no_automatic_promotion(tmp_path, capsys, case, expected):
    with pytest.raises(review.RepairError):
        run(tmp_path, **case)
    log = capsys.readouterr().out
    assert expected in log and "TIMING ONLY" not in log


def test_real_header_reader_does_not_read_pixels(tmp_path):
    dicom = pytest.importorskip("pydicom")
    ds = dicom.Dataset()
    ds.file_meta = dicom.dataset.FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = dicom.uid.ExplicitVRLittleEndian
    ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.SOPInstanceUID = "1.2", "1.3", "1.4"
    ds.SOPClassUID = dicom.uid.MRImageStorage
    ds.SeriesDate, ds.SeriesTime = "20010101", "120000"
    ds.EchoNumbers = 2
    ds.PatientName = "PRIVATE"
    path = tmp_path / "test.dcm"
    ds.save_as(path, enforce_file_format=True)
    with patch.object(dicom, "dcmread", wraps=dicom.dcmread) as read:
        row, _ = review.read_header(path)
    assert read.call_args.kwargs["stop_before_pixels"] is True
    assert row["SeriesTime"] == "120000" and row["EchoNumbers"] == "2" and "PatientName" not in row


@pytest.mark.parametrize("component,token", [("MAGNITUDE", "M"), ("PHASE", "P")])
def test_enhanced_xa_without_top_level_role_tr_or_echo(tmp_path, component, token):
    dicom = pytest.importorskip("pydicom")
    ds = dicom.Dataset()
    ds.file_meta = dicom.dataset.FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = dicom.uid.ExplicitVRLittleEndian
    ds.StudyInstanceUID, ds.SeriesInstanceUID = "1.2", "1.3"
    ds.SOPClassUID = dicom.uid.EnhancedMRImageStorage
    ds.SeriesDescription = "UGR_TR1615"
    ds.SeriesNumber = 13
    ds.ImageType = ["ORIGINAL", "PRIMARY", "MIXED", "NONE"]
    shared, timing, frame, kind, echo = (dicom.Dataset() for _ in range(5))
    timing.RepetitionTime = 1615
    shared.MRTimingAndRelatedParametersSequence = [timing]
    kind.ComplexImageComponent = component
    frame.MRImageFrameTypeSequence = [kind]
    frame.MREchoSequence = [echo]
    ds.SharedFunctionalGroupsSequence = [shared]
    ds.PerFrameFunctionalGroupsSequence = [frame, frame]
    files = []
    for i, te in enumerate((67.02, 13.8, 31.54, 49.28)):
        ds.SOPInstanceUID = f"1.4.{i}"
        echo.EffectiveEchoTime = te
        files.append(tmp_path / f"echo{i}.dcm")
        ds.save_as(files[-1], enforce_file_format=True)
    groups, errors = collect_headers(files, review.read_header)
    assert not errors
    assert token in groups[0]["fields"]["ImageType"]
    assert groups[0]["fields"]["RepetitionTime"] == {"1615.0"}
    assert review.echo_counts(groups[0]) == {"1": 1, "2": 1, "3": 1, "4": 1}


def staged_visit(root):
    from test_duplicate_task_series import episode, save
    import nibabel as nib
    import numpy as np

    behavior(root)
    data, rows = [], []
    for n, task, start, volumes in ((9, "UGR", "115800", 31), (13, "UGR", "120000", 240),
                                    (17, "UGR", "121000", 240), (21, "SocialDoors_face", "122000", 218),
                                    (25, "SocialDoors_doors", "123000", 218)):
        rows.extend(episode(n - 2, task, volumes * 4))
        for offset, row in zip((-2, -1, 0, 1), rows[-4:]):
            for i in range(row.dim4):
                data.append(dict(StudyInstanceUID="study", SeriesInstanceUID=str(n+offset),
                                 SOPInstanceUID=f"{n+offset}-{i}", SeriesNumber=str(n+offset),
                                 SeriesDescription=row.series_description, ProtocolName=row.protocol_name,
                                 SeriesDate="20010101", SeriesTime=start, NumberOfFrames="51",
                                 TemporalPositionIdentifier="", ImageType=["P" if offset % 2 else "M"],
                                 EchoNumbers=f"te:{10*(i%4+1)}", EchoTime=str(10*(i%4+1)), RepetitionTime="1615"))
    save(root, rows, "11203", "02")
    source = review.primary_source_dir(root, "11203", "02") / "scans/1/x/DICOM/files"
    source.mkdir(parents=True)
    (source / "test.dcm").touch()
    func = root / "bids/sub-11203/ses-02/func"
    func.mkdir()
    for task, run_id, number, volumes in review.RUNS:
        stem = f"sub-11203_ses-02_task-{task}_run-{run_id}"
        (func / f"{stem}_echo-1_sbref.json").write_text(json.dumps(dict(SeriesNumber=number-2)))
        (func / f"{stem}_echo-1_sbref.nii.gz").write_bytes(b"reference")
        image = nib.Nifti1Image(np.zeros((2, 2, 2, volumes), dtype=np.int16), np.eye(4))
        image.header.set_zooms((1, 1, 1, 1.615))
        for part, series in (("mag", number), ("phase", number+1)):
            for i in range(1, 5):
                base = func / f"{stem}_echo-{i}_part-{part}_bold"
                nib.save(image, base.with_suffix(".nii.gz"))
                base.with_suffix(".json").write_text(json.dumps(dict(
                    SeriesNumber=series, EchoTime=i*0.01, RepetitionTime=1.615)))
    return collect_headers(data, lambda row: (row, 0))


def test_exact_visit_and_negative_controls(tmp_path):
    groups, errors = staged_visit(tmp_path)
    assert not errors
    with patch.object(review, "collect_headers", return_value=(groups, errors)), \
         patch.object(review, "verify_behavior") as verify:
        def check():
            check_wave2_stage.check_stage(tmp_path, "11203", 2, tmp_path, tmp_path)

        check()
        verify.assert_called_once_with(tmp_path)
        for part, bad, error in (("echo-1_sbref", 7, "SBRef"),
                                 ("echo-3_part-phase_bold", 10, "phase"),
                                 ("echo-1_part-mag_bold", 17, "mag")):
            path = next(tmp_path.rglob(f"*_task-ugr_run-1_{part}.json"))
            original = path.read_text()
            path.write_text(json.dumps(dict(json.loads(original), SeriesNumber=bad)))
            with pytest.raises(ValueError, match=error):
                check()
            path.write_text(original)
        groups[2]["echoes"]["te:10"] -= 1
        with pytest.raises(ValueError, match="Series 9"):
            check()
