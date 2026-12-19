"""Offline verification and dependency checks use synthetic data only."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import audit_tedana_retirement as audit
import freeze_tedana as fr


def test_snapshot_and_removed_source(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    out = tmp_path / "shards"
    out.mkdir()
    source = root / "manifest.json"
    source.write_bytes(b"{}")
    original = source.stat()
    batches = {"": {source.name: [2, original.st_mtime_ns]}}
    anchor = fr.snapshot(root, out, batches, "0000", [""])
    assert audit.live_inventory(root, batches) == 1
    source.rename(tmp_path / "retained-for-test")
    with pytest.raises(ValueError, match="missing"):
        audit.live_inventory(root, batches)
    result = audit.inspect_shard(tmp_path, "0000", [""], batches, anchor, {})
    assert result[2]["manifest.json"] == b"{}"
    with pytest.raises(ValueError, match="receipt changed"):
        audit.inspect_shard(tmp_path, "0000", [""], batches, "wrong", {})


def test_original_digest():
    key = "benchmark/nss-fastica/one"
    inputs = {"one": {"inputs": {"a": 1}}}
    record = {"outputs": {"file": {"size": 5, "mtime_ns": 4, "sha256": "expected"}},
              "contract": dict(inputs["one"], tedana_version="26.0.3", command=["tedana"]),
              "optcom_data_sha256": "abc"}
    rows = {key + "/file": {"stamp": [5, 4], "sha256": "expected"},
            key + "/cohort_success.json": {}}
    assert audit.validate_fit(key, record, rows, inputs)[0] == "one"
    rows[key + "/file"]["sha256"] = "wrong"
    with pytest.raises(ValueError, match="digest"):
        audit.validate_fit(key, record, rows, inputs)


def test_links_and_drift(tmp_path):
    cohort = tmp_path / "cohort"
    cohort.mkdir()
    folder = tmp_path / "test"
    folder.mkdir()
    (folder / "missing").symlink_to(cohort / "missing.nii.gz")
    (folder / "linked_folder").symlink_to(cohort)
    assert len(audit.find_links(folder, cohort)) == 2
    other = tmp_path / "other"
    other.write_text("now")
    assert str(other) in audit.protected_changes({"protected": {str(other): [0, 3]}})


def test_no_write_if_unsealed(tmp_path):
    with pytest.raises(TimeoutError):
        audit.wait_for_archive(tmp_path, 0)
    assert not list(tmp_path.iterdir())


def test_source_link_refusal(tmp_path):
    src = tmp_path / "actual"
    src.write_bytes(b"test")
    p = tmp_path / "symlink"
    p.symlink_to(src)
    with pytest.raises(ValueError):
        audit.store_copy(p, tmp_path / "copied", fr.sha(src))
    assert not (tmp_path / "copied").exists()
