"""Only the four reviewed Wave 2 runs can enter the add-on batch."""
import json
from pathlib import Path

import pytest

from test_wave2_evs import put
import run_11203_stats as visit


def test_visit_gate(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    excluded = root / "excluded"
    excluded.mkdir()
    put(root / "bids/participants.tsv", "participant_id\nsub-11203\n")
    put(root / visit.FINISH / "subjects.txt", "11203\n")
    put(root / visit.INTAKE / "bids-passed.txt", "11203\n")
    put(root / visit.INTAKE / "inventory.json", json.dumps({"sessions": [
        dict(subject="11203", session="02", status="new_session_candidate")]}))
    hold = put(root / "code/task_availability_holds.tsv", "subject\tsession\ttask\trun\n11203\t01\tdoors\t1\n")
    lines = ["subject\tsession\ttask\trun\timaging_qc_outlier\tqc_complete\tmissing_metrics\tmriqc_json"]
    for key in visit.KEYS:
        stem = visit.wave.measure.label(dict(zip(visit.audit.KEY, key)))
        func = root / "bids/sub-11203/ses-02/func"
        put(func / f"{stem}_events.tsv", "onset\n1\n")
        for i in range(1, 5):
            for part in ("mag", "phase"):
                for ext in ("nii.gz", "json"):
                    put(func / f"{stem}_echo-{i}_part-{part}_bold.{ext}", "1")
        iqm = visit.processing.iqm(root, "11203", stem).relative_to(root)
        lines.append("\t".join((*key, "TRUE", "TRUE", "", str(iqm))))
    table = put(root / visit.FINISH / "qc/run_qc.tsv", "\n".join(lines) + "\n")
    monkeypatch.setattr(visit.processing, "verify_products", lambda *a: None)
    visit.reviewed(root, excluded)  # No baseline spillover or exclusion by imaging flag.
    saved = table.read_text()
    table.write_text(saved.replace("TRUE\tTRUE", "TRUE\tFALSE", 1))
    with pytest.raises(ValueError, match="incomplete"):
        visit.reviewed(root, excluded)
    table.write_text(saved)
    hold.write_text(hold.read_text().replace("01", "02"))
    with pytest.raises(ValueError, match="hold"):
        visit.reviewed(root, excluded)


@pytest.mark.parametrize("failure", ["preflight", "l2", None])
def test_barriers_and_resumption(tmp_path, monkeypatch, failure):
    root = tmp_path.resolve()
    frozen = put(root / visit.wave.INPUTS / "plan.json", "original December plan")
    monkeypatch.setattr(visit, "reviewed", lambda *args: None)
    monkeypatch.setattr(visit.wave, "setup_afni", lambda *args: {})
    preflights, fit, second, checks = set(), set(), set(), set()

    def preflight(root, state, key, contract, locks):
        if failure == "preflight" and key == visit.KEYS[1]:
            raise ValueError("rejected design")
        preflights.add(key)
        return dict(zip(visit.audit.KEY, key), key=key[2] + key[3])

    def fit_one(job, *args):
        assert preflights == set(visit.KEYS)
        assert job["key"] not in fit
        fit.add(job["key"])

    def plan(state, runs, variant):
        assert len(fit) == 4
        assert variant == visit.wave.VARIANT
        (state / "l2-preflight").mkdir(exist_ok=True)
        return dict(pairs=[dict(key="u", output="u", task="ugr", input_keys=["ugr1", "ugr2"]),
                           dict(key="s", output="s", task="socialdoors", input_keys=["socialdoors1", "doors1"])],
                    single_ugr=[])

    def l2(pair, jobs, state, locks, launch):
        name = pair["task"]
        if name in second:
            return "reused"
        if not launch:
            if failure == "l2" and name == "socialdoors":
                raise ValueError("unverified L2")
            checks.add(name)
            return "ready"
        assert checks == {"ugr", "socialdoors"}
        second.add(name)
        return "completed"

    monkeypatch.setattr(visit, "preflight", preflight)
    monkeypatch.setattr(visit.wave, "fit", fit_one)
    monkeypatch.setattr(visit.wave, "verify_ready", lambda job: job["key"] in fit)
    monkeypatch.setattr(visit.l2, "plan", plan)
    monkeypatch.setattr(visit.stats, "execute_l2", l2)
    if failure:
        with pytest.raises(ValueError, match="PREFLIGHT|unverified L2"):
            visit.run(root, root, (), True)
        assert not second
        assert len(fit) == (0 if failure == "preflight" else 4)
    else:
        visit.run(root, root, (), False)
        assert not fit and not second
        visit.run(root, root, (), True)
        assert second == {"ugr", "socialdoors"}
        visit.run(root, root, (), True)
    assert frozen.read_text() == "original December plan"


def test_changed_plan_is_not_replaced(tmp_path):
    path = put(tmp_path / "plan.json", '{"old":true}')
    with pytest.raises(ValueError, match="preserved"):
        visit.freeze(path, {"old": False})
    assert json.loads(path.read_text()) == {"old": True}


def test_check_without_plan_does_not_create_outputs(tmp_path):
    with pytest.raises(ValueError, match="No saved 11203 L1 plan"):
        visit.check(tmp_path.resolve(), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("problem", [None, "input", "design", "partial"])
def test_resume_uses_saved_designs_only(tmp_path, monkeypatch, problem):
    state = tmp_path.resolve()
    runs = []
    for key in visit.KEYS:
        name = visit.wave.measure.label(visit.afni_row(state, key))
        design = put(state / "designs" / name / "target6.fsf", "preflight")
        conf = put(state / "confounds" / f"{name}_desc-FmriprepOnlyConfounds.tsv", "1")
        runs.append(dict(key=name, output=str(state / (name + ".feat")),
                         rendered=str(design), fsf_sha256=visit.wave.measure.digest(design),
                         inputs=[visit.base.signature(conf)], confounds=str(conf)))
    if problem == "input":
        Path(runs[-1]["confounds"]).write_text("different")
    if problem == "design":
        Path(runs[-1]["rendered"]).write_text("different")
    if problem == "partial":
        Path(runs[-1]["output"]).mkdir()
    checked, submitted = [], []
    verify = visit.wave.verify_ready
    monkeypatch.setattr(visit, "saved_runs", lambda *args: (state, runs))
    monkeypatch.setattr(visit.wave, "verify_ready", lambda job: job == runs[0] or verify(job))
    monkeypatch.setattr(visit.wave, "check_design", lambda fsf, job: checked.append(job))
    monkeypatch.setattr(visit, "finish", lambda *args: submitted.extend(args[-1]))
    if problem:
        with pytest.raises(ValueError, match="changed|Unverified"):
            visit.resume(state, state, ())
        assert not submitted
    else:
        visit.resume(state, state, ())
        assert checked == submitted == runs[1:]
        assert not (state / "l2-preflight").exists()


@pytest.mark.parametrize("problem", [None, "AFNI", "L1", "L2", "pairing"])
def test_saved_products_only(tmp_path, monkeypatch, capsys, problem):
    root = tmp_path.resolve() / "linux2"
    inputs = root / visit.wave.INPUTS
    state = inputs / "sub-11203_ses-02"
    runs, pairs = [], []
    for key in visit.KEYS:
        row = visit.afni_row(root, key)
        name = visit.wave.measure.label(row)
        task, run = key[2:]
        family, model = ("ugr", 3) if task == "ugr" else ("socdoors", 1)
        repo = root.parent / f"rf1-sra-{family}"
        folder = repo / "derivatives" / visit.wave.VARIANT / "sub-11203/ses-02"
        output = folder / f"L1_task-{task}_ses-02_model-{model}_type-act_run-{run}_sm-0.feat"
        image = inputs / "after/runs" / name / visit.wave.smooth.image_name(row)
        runs.append(dict(zip(visit.audit.KEY, key), key=name, root=str(repo), model=model,
                         nvol=240 if task == "ugr" else 218, output=str(output), original=row["input_bold"],
                         bold=str(image), before_mm=3.5, after_mm=5.8))
    for first, second in [(runs[1], runs[0]), (runs[2], runs[3])]:
        task, model = first["task"], first["model"]
        output = Path(first["output"]).parent / f"L2_task-{task}_ses-02_model-{model}_type-act_sm-0.gfeat"
        pairs.append(dict(task=task, input_keys=[first["key"], second["key"]],
                          ncopes=visit.l2.NCOPES[task], output=str(output)))
    if problem == "pairing":
        pairs[0]["input_keys"].reverse()
    put(state / "plan.json", json.dumps(dict(runs=runs, afni={})))
    put(state / "l2-preflight/plan.json", json.dumps(dict(pairs=pairs, single_ugr=[])))
    monkeypatch.setattr(visit, "reviewed", lambda *args: None)
    monkeypatch.setattr(visit.wave.measure, "signatures", lambda row: {})
    monkeypatch.setattr(visit.wave.measure, "validate_existing", lambda *args: {"classic_fwhm_combined": 3.5})
    monkeypatch.setattr(visit.wave.smooth, "verify_run",
                        lambda *args: {"classic_fwhm_combined": 5.7 if problem == "AFNI" else 5.8})
    monkeypatch.setattr(visit.wave, "verify_ready", lambda job: not (problem == "L1" and job == runs[-1]))
    verified = []

    def verify(pair, jobs, folder, locks, launch):
        assert not launch and folder == state
        verified.append(pair)
        return "ready" if problem == "L2" and pair == pairs[-1] else "reused"

    monkeypatch.setattr(visit.stats, "execute_l2", verify)
    if problem:
        with pytest.raises(ValueError, match=problem):
            visit.check(root, root)
        assert "CHECK PASSED" not in capsys.readouterr().out
    else:
        visit.check(root, root)
        assert verified == pairs
        assert "CHECK PASSED" in capsys.readouterr().out
