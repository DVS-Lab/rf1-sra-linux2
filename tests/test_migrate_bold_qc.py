import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import migrate_bold_qc as m


def visit(root, sub="11203"):
    folder = root / f"bids/sub-{sub}/ses-02/func"
    folder.mkdir(parents=True)
    image = folder / f"sub-{sub}_ses-02_task-ugr_run-1_echo-2_part-mag_bold.nii.gz"
    image.write_bytes(b"raw")
    return (sub, "02"), {image}


def test_native_and_flat_checks(tmp_path):
    root = tmp_path.resolve()
    key, images = visit(root)
    image, = images
    out = root / "derivatives" / m.mq.DIRECTORY
    pq, side, flat = m.mq.products(image, root / "bids", out)
    pq.parent.mkdir(parents=True)
    assert m.classify(root, key, images) == "missing"
    pq.write_bytes(b"x")
    assert m.classify(root, key, images) == "hold"
    info = dict(mriqc_version="26.1.1", modality="bold")
    side.write_text(json.dumps(info))
    flat.write_text(json.dumps(dict(info, rf1_parquet_bytes=1)))
    assert m.classify(root, key, images) == "hold"
    flat.write_text(json.dumps(dict(info, rf1_parquet_bytes=1, tsnr=12, fd_mean=.1)))
    assert m.classify(root, key, images) == "complete"
    image.with_name(image.name.replace("echo-2", "echo-1")).touch()
    assert m.classify(root, key, images) == "hold"
    with pytest.raises(ValueError, match="changed"):
        m.worker(root, key, images, root, ())


@pytest.mark.parametrize("problem", [None, "hold", "failure"])
def test_migrate_restart(tmp_path, monkeypatch, problem):
    old, new = ("11085", "02"), ("11203", "02")
    visits = {old: set(range(372)), new: set(range(2437))}
    statuses = {old: "complete", new: "hold" if problem == "hold" else "missing"}
    monkeypatch.setattr(m, "inventory", lambda *args: visits)
    monkeypatch.setattr(m, "classify", lambda root, key, images: statuses[key])
    launched, refreshed = [], []

    def worker(root, key, *args):
        assert key == new and not launched
        launched.append(key)
        if problem == "failure":
            raise ValueError("failed")
        statuses[key] = "complete"

    monkeypatch.setattr(m, "worker", worker)
    monkeypatch.setattr(m, "refresh", lambda *args: refreshed.append(True))
    if problem:
        with pytest.raises(ValueError):
            m.migrate(tmp_path, tmp_path, 1, ())
        assert not refreshed
        assert launched == ([new] if problem == "failure" else [])
    else:
        m.migrate(tmp_path, tmp_path, 1, ())
        m.migrate(tmp_path, tmp_path, 1, ())
        assert refreshed and launched == [new]


def test_failed_staged_check_preserves_qc(tmp_path, monkeypatch):
    canonical = tmp_path / "qc"
    canonical.mkdir()
    original = canonical / "run_qc.tsv"
    original.write_text("old")
    def run(cmd, **kwargs):
        if "check" in cmd:
            raise ValueError("incomplete")
    monkeypatch.setattr(m.subprocess, "run", run)
    with pytest.raises(ValueError, match="incomplete"):
        m.refresh(tmp_path, tmp_path)
    assert original.read_text() == "old"
