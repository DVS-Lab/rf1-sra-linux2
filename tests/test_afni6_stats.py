import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import nibabel as nib
import numpy as np
import pytest

from test_wave2_evs import put, task_batch
import run_afni6_stats as stats
from afni6_models import TRUST, shared


def test_selection_is_task_and_session_specific(tmp_path):
    put(tmp_path / "bids/participants.tsv", "participant_id\tage\nsub-11201\t25\nsub-10716\t66\n")
    put(tmp_path / "code/task_availability_holds.tsv", "subject\tsession\ttask\trun\n11201\t01\tugr\t1\n")
    put(tmp_path / "qc/run_disposition.tsv", "subject\tsession\ttask\trun\tdecision\n10716\t01\tugr\t1\texclude\n")
    rows = {(sub, ses, "ugr", str(r)): dict(source="historical", imaging_qc_outlier=True)
            for sub in ("10716", "11201") for ses in ("01", "02") for r in (1, 2)}
    rows["11201", "02", "ugr", "1"]["source"] = "wave2"
    keys, held = stats.select(tmp_path, "ugr", rows)
    assert len(keys) == 4 and all(k[3] == "2" for k in keys)
    assert len(held) == 3


def test_failed_visit_does_not_create_false_single(tmp_path, monkeypatch):
    keys = [("12345", ses, "ugr", run) for ses in ("01", "02") for run in ("1", "2")]
    monkeypatch.setattr(stats, "select", lambda *a: (keys, {}))
    monkeypatch.setattr(stats, "isolate", lambda *a: None)
    monkeypatch.setattr(stats, "freeze_task", lambda *a: [])

    def fit(root, state, family, key, *args):
        if key == keys[0]:
            raise ValueError("bad design")
        return dict(zip(stats.audit.KEY, key), key="".join(key))

    def plan(state, runs, *args, **kw):
        assert [r["session"] for r in runs] == ["02", "02"]
        (state / "l2-preflight").mkdir()
        return dict(pairs=[{}], unpaired_l1=[])

    monkeypatch.setattr(stats, "historical_l1", fit)
    monkeypatch.setattr(stats.l2, "plan", plan)
    jobs, _, failed = stats.history(tmp_path, tmp_path, dict(zip(keys, keys)),
                                    SimpleNamespace(family="ugr", launch=True, jobs=2), ())
    assert len(jobs) == 3 and failed == {keys[0]}


def test_held_all_missed_decisions(tmp_path):
    put(tmp_path / "bids/participants.tsv", "participant_id\nsub-11125\n")
    put(tmp_path / "code/task_availability_holds.tsv", "subject\tsession\ttask\trun\n")
    rows = {("11125", ses, task, "1"): dict(source="historical")
            for ses in ("01", "02") for task in ("socialdoors", "doors")}
    keys, held = stats.select(tmp_path, "socdoors", rows)
    assert len(keys) == len(held) == 2 and all(key[1] == "02" for key in keys)


def test_launcher_publishes_each_family_despite_failure(tmp_path):
    script = (Path(stats.__file__).parent / "start_afni6_stats.sh").read_text()
    script = script.replace("/ZPOOL/data/tools/anaconda/tug87422/envs/tedana-26.0.3/bin/python", "/bin/bash")
    put(tmp_path / "launch", script)
    put(tmp_path / "code/run_logged.sh", 'echo "$@" >> calls\n[[ "$2" != *-socdoors ]]\n')
    for folder in ("work", "derivatives"):
        (tmp_path / folder).mkdir()
    # Test the batch loop on hosts without the Linux flock utility.
    result = subprocess.run(["bash", "-c", "flock(){ :; }; source launch test abc"], cwd=tmp_path)
    assert result.returncode == 1
    calls = (tmp_path / "calls").read_text().splitlines()
    assert len(calls) == 5
    for call, family in zip(calls, ["wave2", "ugr", "socdoors", "trust", "sharedreward"]):
        assert f"--label test-{family} --include-full-log --publish --" in call
        assert f"run_afni6_stats.py {family} --project {tmp_path}" in call
        assert call.endswith("--launch")


def repo_path(family):
    source = Path(os.environ.get(f"RF1_TEST_{family.upper()}",
                                 Path(__file__).resolve().parents[2] / f"rf1-sra-{family}"))
    if not source.is_dir():
        pytest.skip(f"{family} repo unavailable")
    return source


def test_same_timing_contract_in_every_task_checkout():
    assert len({(repo_path(f) / "code/l1_timing.py").read_bytes() for f in stats.TASKS}) == 1
    for family in stats.TASKS:
        for template in (repo_path(family) / "templates").glob("L1_*.fsf"):
            assert [line for line in template.read_text().splitlines()
                    if line.startswith("set fmri(tr)")] == ["set fmri(tr) TR_INFO"]


def test_reward_production_manifest():
    keys = stats.reward_list(repo_path("sharedreward"))
    assert {k[-1] for k in keys if k[0] == "10668"} == {"1", "2"}
    assert {k[-1] for k in keys if k[0] == "10657"} == {"2"}


def test_trust_structural_handoff():
    keys = stats.trust_list(Path(stats.__file__).resolve().parents[1])
    assert not keys & stats.SOURCE_HOLDS
    assert {k[-1] for k in keys if k[0] == "10668"} == {"1"}
    assert ("11201", "01", "trust", "1") in keys


def test_trust_partial_run_is_model_only_and_fail_closed(tmp_path, monkeypatch):
    review = stats.review_trust_11201
    root = tmp_path / "rf1-sra-linux2"
    roster = Path(stats.__file__).resolve().parents[1] / "qc/trust_analysis/run_eligibility.tsv"
    put(root / "qc/trust_analysis/run_eligibility.tsv", roster.read_text())
    keys = stats.trust_list(root)
    rows = {k: dict(source="historical") for k in keys}
    put(root / "bids/participants.tsv", "participant_id\n" +
        "".join(f"sub-{sub}\n" for sub in sorted({k[0] for k in keys})))
    put(root / "code/task_availability_holds.tsv", "subject\tsession\ttask\trun\n")
    events = stats.audit.input_paths(root, *review.KEY)["events"]
    put(events, "trial_type\nchoice_stranger\noutcome_stranger_defect\n")
    monkeypatch.setattr(review, "EVENTS_SHA", hashlib.sha256(events.read_bytes()).hexdigest())
    template = Path("templates/L1_task-trust_model-1_type-act.fsf")
    target = tmp_path / "rf1-sra-trust" / template
    put(target, (repo_path("trust") / template).read_text())
    selected, held = stats.select(root, "trust", rows)
    assert set(selected) == keys - {review.KEY} and held == {review.KEY: review.REASON}
    state = root / stats.STATE / "trust"
    log = state / "logs" / f"{review.STEM}.ev.log"
    put(log, "ERROR: scientifically required non-miss EV categories are absent: outcome_stranger_recip\n")
    status = state / "l1-status.json"
    runs = [dict(key=stats.measure.label(dict(zip(stats.audit.KEY, k)))) for k in selected]
    put(status, json.dumps(dict(launched=True, failed=[review.KEY], runs=runs)))
    before = status.read_bytes()
    review.check_original(root)
    assert status.read_bytes() == before and stats.trust_list(root) == keys
    put(status, json.dumps(dict(launched=True, failed=[review.KEY, selected[0]], runs=runs[1:])))
    with pytest.raises(ValueError, match="failure list"):
        review.check_original(root)
    put(log, "ERROR: events file missing\n")
    with pytest.raises(ValueError, match="original EV error"):
        review.check_original(root)
    put(target, target.read_text().replace("con_real12.9", "con_real12.8"))
    with pytest.raises(ValueError, match="contrasts changed"):
        stats.select(root, "trust", rows)
    put(events, "trial_type\noutcome_stranger_recip\n")
    with pytest.raises(ValueError, match="events changed"):
        stats.select(root, "trust", rows)


@pytest.mark.parametrize("family", list(stats.TASKS))
def test_sibling_code_fingerprints(tmp_path, family):
    records = stats.freeze_task(repo_path(family), family, tmp_path)
    stats.base.verify_signatures(records)
    put(tmp_path / "task-code.json", "[]")
    with pytest.raises(ValueError, match="code changed"):
        stats.freeze_task(repo_path(family), family, tmp_path)


def fake_afni(root, key, tr=1.615, nvol=100):
    row = dict(zip(stats.audit.KEY, key), source="historical", before_mm="4.8", after_mm="5.28")
    paths = stats.audit.input_paths(root, *key)
    img = nib.Nifti1Image(np.zeros((2, 2, 2, nvol)), np.eye(4))
    img.header.set_zooms((1, 1, 1, tr))
    put(paths["bids_bold"].with_suffix("").with_suffix(".json"), json.dumps(dict(RepetitionTime=tr)))
    for path in (paths["bids_bold"], paths["bold"]):
        path.parent.mkdir(parents=True, exist_ok=True)
        nib.save(img, path)
    name = stats.measure.label(row)
    source = paths["bold"].with_name(name + "_part-mag_desc-confounds_timeseries.tsv")
    fields = [f for f in stats.base.DESIRED_FMRIPREP_COLUMNS if f != "a_comp_cor_05"] + ["cosine00", "tedana_noise"]
    np.savetxt(source, np.random.default_rng(0).normal(size=(nvol, len(fields))),
               delimiter="\t", header="\t".join(fields), comments="")
    mask = put(paths["bold"].with_name(paths["bold"].name.replace("_desc-preproc_bold.", "_desc-brain_mask.")), "mask")
    folder = root / stats.wave.EVALUATION / "runs" / name
    folder.mkdir(parents=True)
    image = folder / stats.wave.smooth.image_name(row)
    shutil.copyfile(paths["bold"], image)
    digest = stats.measure.digest(image)
    put(folder / "receipt.json", json.dumps(dict(target_mm=6, output_sha256=digest,
        input_hashes=stats.measure.signatures(dict(input_bold=paths["bold"], input_mask=mask)))))
    return dict(row, original=str(paths["bold"]), mask=str(mask), bold=str(image), sha256=digest)


def test_ugr_tr_needs_agreement(tmp_path):
    key = ("10001", "01", "ugr", "1")
    paths = stats.audit.input_paths(tmp_path, *key)
    row = fake_afni(tmp_path, key, tr=1.71)
    sidecar = stats.wave.confirm_acquisition_tr(paths, row["bold"], 100, 1.71)
    with pytest.raises(ValueError, match="time axis"):
        stats.wave.confirm_acquisition_tr(paths, row["bold"], 240, 1.71)
    put(sidecar, '{"RepetitionTime":1.615}')
    with pytest.raises(ValueError, match="BIDS sidecar TR"):
        stats.wave.confirm_acquisition_tr(paths, row["bold"], 100, 1.71)


def test_ugr_targeted_recovery(tmp_path, monkeypatch):
    if not all(shutil.which(c) for c in ("feat_model", "fslnvols")):
        pytest.skip("FSL unavailable")
    monkeypatch.setenv("FSLOUTPUTTYPE", "NIFTI_GZ")
    root, _, _, _ = task_batch(tmp_path)
    repo = tmp_path / "rf1-sra-ugr"
    l2 = "templates/L2_task-ugr_model-3_type-act.fsf"
    put(repo / l2, (repo_path("ugr") / l2).read_text())
    state = root / stats.STATE / "ugr"
    (state / "logs").mkdir(parents=True)
    stats.freeze_task(repo, "ugr", state)
    keys = list(stats.UGR_REVIEWED_EVENTS)
    timing, constant, partner = keys
    rows, hashes = {}, {}
    for key in keys:
        data = (repo_path("ugr") / "tests/fixtures/synthetic_ugr_events.tsv").read_text()
        if key == constant:
            data = data.replace("\tsocial\t32\t14\treject\t2\t0\t14\t",
                                "\tsocial\t32\t10\treject\t2\t0\t10\t")
        events = put(stats.audit.input_paths(root, *key)["events"], data)
        hashes[key] = stats.measure.digest(events)
        rows[key] = fake_afni(root, key, tr=1.710 if key == timing else 1.615, nvol=240)
    monkeypatch.setattr(stats, "UGR_REVIEWED_EVENTS", hashes)
    monkeypatch.setattr(stats, "registry", lambda *a: rows)
    monkeypatch.setattr(stats, "select", lambda *a: (keys, {}))
    if not (Path(os.environ.get("FSLDIR", "")) / "etc/flirtsch/ident.mat").is_file():
        pytest.skip("FSL identity matrix unavailable")
    real_run = subprocess.run
    fits = []

    def mock_fit(cmd, **kwargs):
        if cmd[0] != "feat":
            return real_run(cmd, **kwargs)
        fsf = Path(cmd[1])
        out = Path(fsf.read_text().split('set fmri(outputdir) "')[1].split('"')[0] + ".feat")
        fits.append(out)
        out.mkdir()
        for ext in (".mat", ".con", ".fsf"):
            shutil.copyfile(fsf.with_suffix(ext), out / ("design" + ext))
        for name in ("mask", "mean_func"):
            put(out / f"{name}.nii.gz", "test")
        for contrast in range(1, 18):
            for kind in ("cope", "varcope", "zstat"):
                put(out / f"stats/{kind}{contrast}.nii.gz", "test")

    monkeypatch.setattr(subprocess, "run", mock_fit)
    second = stats.historical_l1(root, state, "ugr", rows[partner], (), True)
    with pytest.raises(ValueError, match="zero-variance"):
        stats.historical_l1(root, state, "ugr", rows[constant], (), True)
    status = put(state / "l1-status.json", json.dumps(dict(launched=True, failed=keys[:2], runs=[second])))
    before = stats.base.signature(status)
    for _ in range(2):
        stats.recover_ugr(root, SimpleNamespace(launch=True), ())
    data = stats.read(state / "recovery/ugr-resolution.json")
    assert len(fits) == 2 and "10817" in str(fits[-1])
    assert "set fmri(tr) 1.710000\n" in (fits[-1] / "design.fsf").read_text()
    assert data["design_only"]["unavailable"] == [6, 11, 12, 14, 15, 17]
    assert before == stats.base.signature(status) and not list(tmp_path.rglob("*.gfeat"))


@pytest.mark.parametrize("task", ["ugr", "socialdoors", "doors", "trust", "sharedreward"])
def test_actual_task_scripts_and_fsl_designs(tmp_path, task, monkeypatch):
    if not all(shutil.which(c) for c in ("feat_model", "fslval", "fslnvols")):
        pytest.skip("FSL unavailable")
    monkeypatch.setenv("FSLOUTPUTTYPE", "NIFTI_GZ")
    family = "socdoors" if task in ("socialdoors", "doors") else task
    source = repo_path(family)
    root = tmp_path / "rf1-sra-linux2"
    repo = tmp_path / f"rf1-sra-{family}"
    if task in ("trust", "sharedreward"):
        key = ("10001", "01", task, "1")
        shutil.copytree(source / "code", repo / "code")
        shutil.copytree(source / "templates", repo / "templates")
        labels = TRUST
        if task == "sharedreward":
            put(repo / stats.SR_LIST, (source / stats.SR_LIST).read_text())
            sr, _ = shared(str(repo))
            labels = [v for i, v in enumerate(sr.LABELS) if i not in sr.OPTIONAL]
        put(stats.audit.input_paths(root, *key)["events"], "onset\tduration\ttrial_type\n" +
            "".join(f"{3*i}\t1\t{label}\n" for i, label in enumerate(labels * 4)))
    else:
        task_batch(tmp_path)
        key = ("10001", "02", task, "1")
    state = root / stats.STATE / family
    (state / "logs").mkdir(parents=True)
    row = fake_afni(root, key, tr=1.710)
    job = stats.historical_l1(root, state, family, row, (), False)
    assert job["after_mm"] == 5.28 and "tedana_noise" not in job["columns"]
    assert job == stats.historical_l1(root, state, family, row, (), False)
    assert "set fmri(smooth) 0\n" in Path(job["rendered"]).read_text()
    assert "set fmri(tr) 1.710000\n" in Path(job["rendered"]).read_text()
    assert not (repo / "derivatives/fsl").exists()
    assert not list(tmp_path.rglob("*.feat"))
    Path(row["bold"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        stats.afni_input(root, row)


@pytest.mark.parametrize("task,count", [("ugr", 17), ("socialdoors", 4), ("trust", 18), ("sharedreward", 34)])
def test_l2_means_reuse_and_no_overwrite(tmp_path, monkeypatch, task, count):
    family = "socdoors" if task == "socialdoors" else task
    repo = tmp_path / f"rf1-sra-{family}"
    state = tmp_path / "state"
    (state / "logs").mkdir(parents=True)
    model = 3 if task == "ugr" else 1
    template = f"templates/L2_task-{task}_model-{model}_type-act.fsf"
    put(repo / template, (repo_path(family) / template).read_text())
    runs = []
    for ses, n in (("01", 1), ("01", 2), ("02", 2)):
        label = "doors" if n == 2 and task == "socialdoors" else task
        run = "1" if task == "socialdoors" else str(n)
        folder = repo / "derivatives" / stats.VARIANT / f"sub-10001/ses-{ses}"
        out = folder / f"L1_task-{label}_ses-{ses}_model-{model}_type-act_run-{run}_sm-0.feat"
        put(out / "stats/dof", "78")
        runs.append(dict(root=str(repo), key=f"{ses}-{label}-{run}", subject="10001", session=ses,
                         task=label, output=str(out), run=run, nvol=100))
    plan = stats.l2.plan(state, runs, stats.VARIANT, allow_incomplete=True)
    pair, = plan["pairs"]
    assert pair["ncopes"] == count and pair["inputs"] == [r["output"] for r in runs[:2]]
    assert plan["unpaired_l1"][0]["key"] == runs[-1]["key"]
    assert not list(tmp_path.rglob("*.gfeat"))
    if task == "sharedreward":
        return  # production additionally checks all non-neutral maps
    jobs = {r["key"]: r for r in runs}
    ident = put(tmp_path / "fsl/etc/flirtsch/ident.mat", "identity")
    monkeypatch.setenv("FSLDIR", str(ident.parents[2]))
    monkeypatch.setattr(stats.wave, "verify_ready", lambda job, **kw: True)
    for job in runs:
        put(stats.base.completion(job), "{}")
        folder = Path(job["output"])
        mean = put(folder / "mean_func.nii.gz", "mean")
        reg = folder / "reg"
        reg.mkdir()
        for name in ("standard2example_func.mat", "example_func2standard.mat", "standard.nii.gz"):
            (reg / name).symlink_to(mean if name.endswith(".gz") else ident)

    def fake_feat(cmd, **kwargs):
        assert cmd == ["feat", Path(pair["rendered"])]
        assert not Path(pair["output"]).exists()
        for p in stats.finish.l2_products(pair):
            put(p, Path(pair["rendered"]).read_text() if p.suffix == ".fsf" else
                "/Matrix\n1\n1\n" if p.suffix == ".mat" else "/Matrix\n1\n")

    monkeypatch.setattr(subprocess, "run", fake_feat)
    assert stats.execute_l2(pair, jobs, state, (), False) == "ready"
    assert stats.execute_l2(pair, jobs, state, (), True) == "completed"
    assert stats.execute_l2(pair, jobs, state, (), True) == "reused"
    put(Path(runs[0]["output"]) / "stats/dof", "79")
    with pytest.raises(ValueError, match="dependencies"):
        stats.execute_l2(pair, jobs, state, (), True)
    (Path(pair["output"]) / "no_tedana_l2_success.json").unlink()
    with pytest.raises(ValueError, match="preserved"):
        stats.execute_l2(pair, jobs, state, (), True)
