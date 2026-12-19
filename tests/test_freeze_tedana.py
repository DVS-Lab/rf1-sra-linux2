"""No production data required."""
from pathlib import Path
import os
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import freeze_tedana as fr


def fixture(tmp_path):
    root = tmp_path / "cohort"
    unit = root / "benchmark/method/run"
    unit.mkdir(parents=True)
    (unit / "figures").mkdir()
    (unit / "figures/file.svg").write_bytes(b"test")
    (unit / "series.nii.gz").write_bytes(b"data")
    (unit / "cohort_success.json").write_text("{}")
    (root / "info").write_text("hello")
    failed = root / "failed-attempts/method/partial"
    failed.mkdir(parents=True)
    (failed / "console.log").write_text("test")
    (failed / "image.nii").write_bytes(b"more")
    stamps = {str(p): [p.stat().st_size, p.stat().st_mtime_ns]
              for p in root.rglob("*") if p.is_file()}
    out = tmp_path / "snapshot"
    out.mkdir()
    return root, out, fr.groups(root, stamps)


def test_copy_resume_and_tamper(tmp_path):
    root, out, data = fixture(tmp_path)
    fr.check_layout(root, data)
    key = "0000"
    args = root, out, data, key, sorted(data)
    first = fr.snapshot(*args)
    assert fr.snapshot(*args) == first
    tar = next(out.rglob("*.tar"))
    with tarfile.open(tar) as f:
        assert set(f.getnames()) == {n for rows in data.values() for n in rows if not fr.image(n)}
    assert len(list(root.rglob("*.nii*"))) == 2
    with tar.open("ab") as f:
        f.write(b"changed")
    with pytest.raises(ValueError, match="altered"):
        fr.snapshot(*args)


@pytest.mark.parametrize("reason", ["link", "hardlink", "change", "missing", "extra", "layout"])
def test_wrong_tree(tmp_path, reason):
    root, out, data = fixture(tmp_path)
    p = root / "benchmark/method/run/series.nii.gz"
    if reason == "link":
        (p.parent / "alias").symlink_to(p)
    elif reason == "hardlink":
        os.link(p, out / "alias")
    elif reason == "change":
        p.write_bytes(b"changed")
    elif reason == "missing":
        p.rename(out / "moved")
    elif reason == "extra":
        (p.parent / "extra.nii.gz").touch()
    else:
        (root / "extra").mkdir()
    with pytest.raises(ValueError):
        fr.check_layout(root, data)
        fr.snapshot(root, out, data, "0000", sorted(data))
    assert not list(out.rglob("complete.json"))


def test_lock_and_scope(tmp_path):
    with pytest.raises(ValueError):
        fr.groups(tmp_path, {str(tmp_path) + "/../info": [0, 0]})
    for p in (tmp_path / fr.COHORT / ".cohort.lock", tmp_path / ".reviewed-install.lock"):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    with fr.locks(tmp_path):
        with pytest.raises(BlockingIOError):
            with fr.locks(tmp_path):
                pass
