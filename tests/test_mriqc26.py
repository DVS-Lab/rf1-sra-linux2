"""Fictitious BIDS inputs and miniature MRIQC 26.1.1 output pairs only."""

from argparse import Namespace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

CODE = Path(__file__).resolve().parents[1] / "code"
sys.path.insert(0, str(CODE))
import mriqc26 as qc
import make_repair_runlists as repair


def put(p, text="test"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def dataset(root):
    base = root / "bids/sub-00012/ses-02"
    for s in ("run-1_T1w", "run-2_T1w", "FLAIR"):
        put(base / f"anat/sub-00012_ses-02_{s}.nii.gz")
    for e in (1, 2):
        for part in ("phase", "mag"):
            put(base / f"func/sub-00012_ses-02_task-mock_run-1_echo-{e}_part-{part}_bold.nii.gz")
    put(base / "dwi/sub-00012_ses-02_dwi.nii.gz")
    put(base / "dwi/sub-00012_ses-02_part-phase_dwi.nii.gz")
    return root / "bids", root / "derivatives" / qc.DIRECTORY


def test_export_readback_and_missing_data(tmp_path, monkeypatch):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    monkeypatch.delenv("RF1_MRIQC_MODALITIES", raising=False)
    bids, out = dataset(tmp_path)
    mods = qc.selection()
    imgs = list(qc.paths(bids, "00012", "02", mods))
    assert len(imgs) == 6 and {m for m, _ in imgs} == set(qc.MODALITIES)
    for mod, image in imgs:
        pq, sidecar, flat = qc.products(image, bids, out)
        put(
            sidecar,
            json.dumps(
                {"mriqc_version": qc.VERSION, "modality": mod, "bids_meta": {"private": "PRIVATE"}}
            ),
        )
        pd.DataFrame([{"tsnr": 32.5, "fd.mean": 0.12, "fwhm.x": 2.3}]).to_parquet(pq, index=False)
        assert pq.name.endswith("+iqms.parquet")
    assert len(qc.issues(bids, out, "00012", "02", mods)) == 6
    qc.export(bids, out, "00012", "02", mods)
    assert not qc.issues(bids, out, "00012", "02", mods)
    assert not repair.add_mriqc_issues([], tmp_path, ["00012"])
    sheet = qc.review(tmp_path, ["00012"])
    assert len(sheet.read_text().splitlines()) == 4
    assert "FLAIR" in sheet.read_text() and "PRIVATE" not in sheet.read_text()
    assert qc.review(tmp_path, ["00012"]) != sheet
    assert json.loads(flat.read_text())["fd_mean"] == 0.12
    assert "PRIVATE" not in flat.read_text()
    old = put(tmp_path / "derivatives/mriqc" / flat.relative_to(out), "old")
    assert old.read_text() == "old"
    sidecar.write_text('{"mriqc_version":"24.0.2"}')
    assert len(qc.issues(bids, out, "00012", "02", mods)) == 1
    assert repair.add_mriqc_issues([], tmp_path, ["00012"]) == {"00012"}
    with pytest.raises(ValueError, match="version"):
        qc.export(bids, out, "00012", "02", ["dwi"])
    assert old.read_text() == "old"


def test_commands_and_quiet_dry_run(tmp_path):
    _, out = dataset(tmp_path)
    for name in (
        "mriqc.sh",
        "check_mriqc.sh",
        "mriqc_group.sh",
        "run_mriqc.sh",
        "mriqc_batch.py",
        "mriqc26.py",
        "pipeline_common.sh",
        "print_subjects.py",
        "pipeline_utils.py",
    ):
        (tmp_path / "code").mkdir(exist_ok=True)
        shutil.copy2(CODE / name, tmp_path / "code")
    ids = put(tmp_path / "list.txt", "00012\n")

    def call(script, *args, modes="", code=0):
        env = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "SOURCEDATA_EXCLUSIONS_ROOT": str(tmp_path / "policy"),
            "SCRATCH_ROOT": str(tmp_path / "scratch"),
        }
        env.pop("MRIQC_IMAGE", None)
        env.pop("RF1_MRIQC_MODALITIES", None)
        if modes:
            env["RF1_MRIQC_MODALITIES"] = modes
        p = subprocess.run(
            ["bash", "code/" + script + ".sh", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )
        assert p.returncode == code, p.stderr + p.stdout
        return p.stdout

    cmd = call("run_mriqc", "--jobs", "1", "--sublist", ids, "--dry-run")
    for expect in (
        "--modalities T1w FLAIR bold dwi",
        "--no-sub",
        "--notrack",
        "mriqc-26.1.1.sif",
        ":/data:ro",
        "derivatives/mriqc-26.1.1:/out",
        "--session-id 02",
    ):
        assert expect in cmd
    assert "--modalities T1w FLAIR --" in call(
        "mriqc", "--dry-run", "00012", "02", modes="T1w FLAIR"
    )
    assert "24.0.2.simg" in call("mriqc", "--dry-run", "--legacy", "00012", "02")
    assert "26.1.1.sif" in call("mriqc_group", "--dry-run")
    call("check_mriqc", "--sublist", ids, "--session", "02", code=1)
    assert not out.exists() and not (tmp_path / "scratch").exists()
    put(tmp_path / "repair.json", "{}")
    assert "24.0.2.simg" in call("mriqc", "--dry-run", "00012", "02")


def test_launch_and_export_share_the_pinned_image(tmp_path, monkeypatch):
    dataset(tmp_path)
    monkeypatch.delenv("RF1_MRIQC_MODALITIES", raising=False)
    for name, value in {
        "SCRATCH_ROOT": str(tmp_path / "work"),
        "RF1_USER": "test",
        "TEMPLATEFLOW_HOME": "/mock",
        "MRIQC_NPROCS": "2",
        "MRIQC_OMP_NTHREADS": "1",
        "MRIQC_MEM_GB": "3",
        "MRIQC_IMAGE": str(put(tmp_path / "test.sif")),
    }.items():
        monkeypatch.setenv(name, value)
    calls = []
    monkeypatch.setattr(qc.subprocess, "run", lambda cmd, check: calls.append(cmd))
    args = Namespace(action="participant", subject="00012", session="02", dry_run=False)
    with pytest.raises(ValueError, match="Incomplete MRIQC"):
        qc.run(args, tmp_path)
    assert len(calls) == 2 and calls[0][1] == "run" and calls[1][1] == "exec"
    assert all(str(tmp_path / "test.sif") in c for c in calls)
    assert "export" in calls[1] and "dwi" in calls[1]
