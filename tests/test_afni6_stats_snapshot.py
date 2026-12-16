from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import afni6_stats_snapshot as snap


def create(folder, name, receipt=True):
    p = folder / f"sub-10001/ses-01/{name}"
    marker = "stats/cope4.nii.gz" if name.startswith("L1") else "cope4.feat/stats/cope1.nii.gz"
    (p / marker).parent.mkdir(parents=True)
    (p / marker).write_bytes(b"image")
    (p / "design.fsf").touch()
    if receipt:
        (p / ("no_tedana_success.json" if name.startswith("L1") else "no_tedana_l2_success.json")).touch()
    return p


def test_paths_and_receipts(tmp_path):
    folder = tmp_path / snap.HISTORY
    a = create(folder, "L1_task-socialdoors_ses-01_model-1_type-act_run-1_sm-0.feat")
    create(folder, "L1_task-doors_ses-01_model-1_type-act_run-1_sm-0.feat", False)
    create(folder, "L1_task-doors_ses-01_model-1_type-ppi_run-1_sm-0.feat")
    b = create(folder, "L2_task-socialdoors_ses-01_model-1_type-act_sm-0.gfeat")
    assert snap.products(folder, "socdoors", 1, 4) == ([a], 1)
    assert snap.products(folder, "socdoors", 2, 4) == ([b], 0)
    assert len(snap.sample([a, b])) == 2


def test_fallback_and_missing_samples(tmp_path, monkeypatch, capsys):
    root = tmp_path / "rf1-sra-linux2"
    (root / "derivatives").mkdir(parents=True)
    folder = tmp_path / "rf1-sra-socdoors/derivatives/fsl"
    monkeypatch.setattr(snap, "PLAN", {"socdoors": (4, 0, 4)})
    snap.budget(root)
    assert "Incomplete estimate" in capsys.readouterr().out
    for task in ("doors", "socialdoors"):
        create(folder, f"L1_task-{task}_ses-01_model-1_type-act_run-1_sm-5.feat", False)
    monkeypatch.setattr(snap, "sample", lambda paths: [snap.TIB, 2 * snap.TIB] if paths else [])
    snap.budget(root)
    message = capsys.readouterr().out
    assert "0/4 historical" in message and "Remaining FEAT estimate: 8.000" in message


def test_logs_not_republished(tmp_path, capsys):
    log = tmp_path / "coordinator"
    log.write_text("Starting ugr: now\nL1 FAILED private details\nL2 FAILED location\n")
    snap.progress(log)
    text = capsys.readouterr().out
    assert "Starting ugr" in text and text.count("this launch: 1") == 2
    assert "private" not in text and "location" not in text
