from pathlib import Path
import shutil
import subprocess

import nibabel as nib
import numpy as np
import pytest

from test_wave2_evs import put
from test_afni6_stats import fake_afni, repo_path
import recover_sharedreward_l2 as sr
from recover_sharedreward_l2 import base, stats


def test_original_scope(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    log = (root / sr.LOG).read_bytes()
    monkeypatch.setattr(sr, "blob", lambda *args: log)
    attempts = sr.original_attempts(root)
    assert list(map(len, attempts)) == [177, 3, 129]
    assert not attempts[2] & (attempts[0] | attempts[1])
    log = log.replace(b"FITTING sub-11435_ses-01_L2-sharedreward", b"")
    with pytest.raises(ValueError, match="launch history"):
        sr.original_attempts(root)


def test_recognized_updates_only(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    for name in sr.TASK_FILES | {sr.CROSSWALK}:
        put(repo / name, name)
    frozen = [base.signature(repo / n) for n in sr.TASK_FILES]
    monkeypatch.setattr(sr, "blob", lambda repo, rev, name: (name if rev == sr.TASK_REV else "updated").encode())
    data = put(tmp_path / "events.tsv", "original")
    job = dict(key="test", root=str(repo), task="sharedreward",
               inputs=[r for r in frozen if r["path"] != str(repo / sr.L2_TEMPLATE)] + [base.signature(data)])
    for name in sr.TIMING_FILES:
        put(repo / name, "updated")
    with pytest.raises(ValueError, match="Frozen input changed"):
        base.verify_signatures(job["inputs"])
    snapshot = sr.TaskSnapshot(repo, frozen, tmp_path)
    snapshot.verify_inputs(job)
    put(data, "modified")
    with pytest.raises(ValueError, match="changed input events.tsv"):
        snapshot.verify_inputs(job)
    put(repo / "code/L1stats.sh", "unknown")
    with pytest.raises(ValueError, match="Not a reviewed"):
        sr.TaskSnapshot(repo, frozen, tmp_path)
    put(repo / "code/L1stats.sh", "updated")
    put(repo / sr.L2_TEMPLATE, "updated")
    with pytest.raises(ValueError, match="Not a reviewed"):
        sr.TaskSnapshot(repo, frozen, tmp_path)


def test_recover_existing_after_phase_update(tmp_path, monkeypatch):
    if not all(shutil.which(c) for c in ("feat_model", "fslnvols", "fslval")):
        pytest.skip("FSL unavailable")
    source = repo_path("sharedreward")
    monkeypatch.setenv("FSLOUTPUTTYPE", "NIFTI_GZ")
    root = tmp_path / "upstream"
    state = root / stats.STATE / "sharedreward"
    (state / "logs").mkdir(parents=True)
    repo = tmp_path / "rf1-sra-sharedreward"
    for folder in ("code", "templates"):
        shutil.copytree(source / folder, repo / folder)
    put(repo / stats.SR_LIST, (source / stats.SR_LIST).read_text())
    frozen = [base.signature(repo / name) for name in sr.TASK_FILES]
    from afni6_models import shared
    policy, _ = shared(str(repo))
    labels = [v for i, v in enumerate(policy.LABELS) if i not in policy.OPTIONAL]
    jobs = {}
    for run in ("1", "2"):
        key = ("10001", "01", "sharedreward", run)
        row = fake_afni(root, key)
        put(stats.audit.input_paths(root, *key)["events"], "onset\tduration\ttrial_type\n" +
            "".join(f"{3*i}\t1\t{label}\n" for i, label in enumerate(labels * 4)))
        job = stats.historical_l1(root, state, "sharedreward", row, (), False)
        jobs[job["key"]] = job

    image = nib.Nifti1Image(np.ones((2, 2, 2)), np.eye(4))
    for job in jobs.values():
        out = Path(job["output"])
        put(out / "stats/dof", "35")
        for ext in ("fsf", "mat", "con"):
            shutil.copyfile(Path(job["rendered"]).with_suffix("." + ext), out / ("design." + ext))
        for name in ["mask", "mean_func"] + [f"stats/{kind}{i}" for i in range(1, 35)
                                              for kind in ("cope", "varcope", "zstat")]:
            nib.save(image, out / (name + ".nii.gz"))
        (out / "reg").mkdir()
        for name in ("standard2example_func.mat", "example_func2standard.mat"):
            (out / "reg" / name).symlink_to(Path(sr.os.environ["FSLDIR"]) / "etc/flirtsch/ident.mat")
        (out / "reg/standard.nii.gz").symlink_to(out / "mean_func.nii.gz")
        base.write_json(base.completion(job), dict(job=job, outputs=[
            base.signature(p) for p in out.rglob("*") if p.is_file()]))
    pair, = stats.l2.plan(state, list(jobs.values()), stats.VARIANT, allow_incomplete=True)["pairs"]
    before = {base.completion(j): base.signature(base.completion(j)) for j in jobs.values()}
    for name in sr.TIMING_FILES:
        put(repo / name, "updated")
    monkeypatch.setattr(sr, "blob", lambda repo, rev, name:
                        (source / name).read_bytes() if rev == sr.TASK_REV else b"updated")
    snapshot = sr.TaskSnapshot(repo, frozen, tmp_path)
    # Only the frozen phase module should ever be imported during verification.
    shared.cache_clear()
    calls = []
    out = Path(pair["output"])

    def fake_feat(cmd, **kwargs):
        assert cmd == ["feat", Path(pair["rendered"])] and not out.exists()
        calls.append(cmd)
        for p in stats.finish.l2_products(pair):
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.name.endswith(".nii.gz"):
                nib.save(image, p)
            else:
                put(p, Path(pair["rendered"]).read_text() if p.suffix == ".fsf" else
                    "/Matrix\n1\n1\n" if p.suffix == ".mat" else "/Matrix\n1\n")

    monkeypatch.setattr(subprocess, "run", fake_feat)
    def inspect(which):
        attempts = tuple({pair["key"]} if i == which else set() for i in range(3))
        return sr.inspect_pair(pair, jobs, state, snapshot, attempts)

    assert inspect(2) == ("ready", None)
    with pytest.raises(ValueError, match="Previously completed"):
        inspect(0)
    with pytest.raises(ValueError, match="Missing or competing"):
        inspect(1)
    assert not calls
    assert stats.execute_l2(pair, jobs, state, (), True, snapshot=snapshot) == "completed"
    assert inspect(0) == ("reused", None)
    receipt = out / sr.RECEIPT
    receipt.unlink()
    with pytest.raises(ValueError, match="Partial"):
        inspect(2)
    broken = out / "cope1.feat/stats/varcope1.nii.gz"
    nib.save(nib.Nifti1Image(np.zeros((2, 2, 2)), np.eye(4)), broken)
    with pytest.raises(ValueError, match="Invalid contrast variance"):
        inspect(1)
    nib.save(image, broken)
    action, payload = inspect(1)
    assert action == "recover" and not receipt.exists()
    sr.record_verified(payload, jobs, snapshot)
    with pytest.raises(FileExistsError):
        sr.record_verified(payload, jobs, snapshot)
    assert inspect(1) == ("reused", None)
    assert stats.execute_l2(pair, jobs, state, (), True, snapshot=snapshot) == "reused"
    assert len(calls) == 1
    assert before == {p: base.signature(p) for p in before}
