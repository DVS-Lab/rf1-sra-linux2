import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import nibabel as nib
import numpy as np
import pytest

from test_wave2_evs import ev, put, task_batch
from test_smoothness_6mm import prepared, setup
import run_wave2_afni6_l1 as l1


@pytest.mark.parametrize("failure,launch", [(True, True), (False, False), (False, True)])
def test_whole_batch_barrier(tmp_path, monkeypatch, failure, launch):
    keys = [(str(10000 + i), "02", "doors", "1") for i in range(19)]
    prepared, fits = set(), []

    def prepare(root, state, key, contract, lock_fds):
        prepared.add(key)
        if failure and key == keys[-1]:
            raise ValueError("one bad design")
        return dict(zip(l1.audit.KEY, key), key=key[0])

    def fit(job, *args):
        assert len(prepared) == 19
        fits.append(job["key"])

    monkeypatch.setattr(l1, "keys", lambda *args: keys)
    monkeypatch.setattr(l1, "preflight", prepare)
    monkeypatch.setattr(l1, "setup_afni", lambda *args: {})
    monkeypatch.setattr(l1, "verify_ready", lambda job: job["key"] in fits)
    monkeypatch.setattr(l1, "fit", fit)
    args = SimpleNamespace(jobs=4, launch=launch, prepare_l2=False)
    if failure:
        with pytest.raises(ValueError, match="1/19 failed; no FEAT"):
            l1.run(tmp_path, None, args, ())
    else:
        l1.run(tmp_path, None, args, ())
    assert len(prepared) == 19
    assert len(fits) == (19 if launch and not failure else 0)


def test_mismatched_or_partial_output_cannot_be_overwritten(tmp_path):
    fsf = put(tmp_path / "target6.fsf", "design")
    out = tmp_path / "L1.feat"
    job = dict(key="example", inputs=[], output=str(out), rendered=str(fsf), fsf_sha256=l1.measure.digest(fsf))
    assert not l1.verify_ready(job)
    put(out / "log.txt", "partial")
    with pytest.raises(ValueError, match="Unverified FEAT"):
        l1.fit(job, tmp_path, ())
    put(l1.base.completion(job), json.dumps({"job": {"old": True}}))
    with pytest.raises(ValueError, match="different inputs"):
        l1.fit(job, tmp_path, ())
    fsf.write_text("new")
    with pytest.raises(ValueError, match="design changed"):
        l1.fit(job, tmp_path, ())


def test_outside_target_pauses_not_excludes(tmp_path, monkeypatch):
    row = dict(subject="10001", session="02", task="ugr", run="1")
    monkeypatch.setattr(l1.measure, "measure", lambda *a: ("verified", ""))
    monkeypatch.setattr(l1.measure, "signatures", lambda *a: {})
    monkeypatch.setattr(l1.measure, "validate_existing", lambda *a: dict(classic_fwhm_combined=4.2))
    monkeypatch.setattr(l1.smooth, "smooth_one", lambda *a: ("verified", {}))
    monkeypatch.setattr(l1.smooth, "verify_run", lambda *a: dict(classic_fwhm_combined=5.3))
    with pytest.raises(ValueError, match="paused, not excluded"):
        l1.smooth_input(tmp_path, row, {})


def test_frozen_wrappers_and_verified_smoothing_reuse(prepared):
    args, (_, bold, mask) = prepared
    assert l1.smooth.plan(args) == 0
    args.output.rename(args.project / "derivatives/smoothness-evaluation-6mm-v1")
    state = args.project / l1.INPUTS
    contract = l1.setup_afni(args.project, state)
    row = dict(subject="10001", session="01", task="ugr", run="1", input_bold=str(bold), input_mask=str(mask))
    image, before, after = l1.smooth_input(state, row, contract)
    assert (before, after) == (4, 6)
    timestamp = image.stat().st_mtime_ns
    assert l1.smooth_input(state, row, contract)[0].stat().st_mtime_ns == timestamp
    image.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="mismatch"):
        l1.smooth_input(state, row, contract)
    assert image.read_bytes() == b"tampered"


def test_real_models_and_feat_model(tmp_path, monkeypatch):
    """Real EVs from synthetic events, real task renderers and FSL; no AFNI or FEAT fits."""
    if not all(shutil.which(name) for name in ("feat_model", "fslnvols")):
        pytest.skip("FSL not present")
    root, finish, specs, excluded = task_batch(tmp_path)
    monkeypatch.setenv("FSLOUTPUTTYPE", "NIFTI_GZ")
    monkeypatch.setattr(l1, "SPECS", specs)
    monkeypatch.setattr(l1, "FINISH", finish.relative_to(root))
    rng = np.random.default_rng(42)
    for key in ev.reviewed_keys(root, finish, specs, excluded):
        paths = ev.audit.input_paths(root, *key)
        img = nib.Nifti1Image(np.zeros((2, 2, 2, 100)), np.eye(4))
        img.header.set_zooms((1, 1, 1, 1.615))
        put(paths["bids_bold"].with_suffix("").with_suffix(".json"), '{"RepetitionTime":1.615}')
        for path in (paths["bids_bold"], paths["bold"]):
            nib.save(img, path)
        stem = paths["events"].name.removesuffix("_events.tsv")
        source = paths["bold"].with_name(stem + "_part-mag_desc-confounds_timeseries.tsv")
        fields = l1.base.DESIRED_FMRIPREP_COLUMNS + ["cosine00", "tedana_noise"]
        np.savetxt(source, rng.normal(size=(100, len(fields))), delimiter="\t", header="\t".join(fields), comments="")
    ev.prepare(root, finish, specs, excluded)
    monkeypatch.setattr(l1, "EV_BATCH", next((root / "work").glob("wave2-evs-*")).relative_to(root))
    expected = l1.keys(root, excluded)
    assert len(expected) == 19

    def fake_afni(state, row, contract):
        path = state / "images" / l1.measure.label(row) / l1.smooth.image_name(row)
        put(path.parent / "receipt.json", "{}")
        shutil.copyfile(row["input_bold"], path)
        return path, 4.8, 6.05

    monkeypatch.setattr(l1, "smooth_input", fake_afni)
    state = root / l1.INPUTS
    monkeypatch.setattr(l1, "setup_afni", lambda *a: {})
    l1.run(root, excluded, SimpleNamespace(jobs=4, launch=False), ())
    jobs = json.loads((state / "plan.json").read_text())["runs"]
    assert [l1.audit.key(j) for j in jobs] == expected
    for job in jobs:
        assert job["columns"] == fields[:-1]
        assert "smoothToFWHM6" in job["bold"] and l1.VARIANT in job["output"]
        fsf = Path(job["rendered"])
        text = fsf.read_text()
        assert "set fmri(smooth) 0\n" in text
    fsf.write_text(text.replace("set fmri(smooth) 0", "set fmri(smooth) 5"))
    with pytest.raises(ValueError, match="unexpected smooth"):
        l1.check_design(fsf, job)
    assert not list(tmp_path.rglob("*.feat"))

    # Simulate only the statistical fit; preserve the real preflight matrices.
    job = jobs[0]
    out = Path(job["output"])
    ident = put(tmp_path / "fsl/etc/flirtsch/ident.mat", "test")
    monkeypatch.setenv("FSLDIR", str(ident.parents[2]))

    def stub_fit(cmd, **kwargs):
        assert cmd == ["feat", job["rendered"]]
        out.mkdir()
        for ext in (".mat", ".con", ".fsf"):
            shutil.copyfile(Path(job["rendered"]).with_suffix(ext), out / ("design" + ext))
        for name in ("mask", "mean_func"):
            put(out / f"{name}.nii.gz", "test")
        for contrast in range(1, 5):
            for kind in ("cope", "varcope", "zstat"):
                put(out / f"stats/{kind}{contrast}.nii.gz", "test")

    monkeypatch.setattr(l1.subprocess, "run", stub_fit)
    l1.fit(job, state, ())
    assert l1.verify_ready(job)
    l1.fit(job, state, ())
    (out / "stats/cope3.nii.gz").unlink()
    with pytest.raises(ValueError, match="changed"):
        l1.fit(job, state, ())
