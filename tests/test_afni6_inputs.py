import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from test_wave2_evs import put
from test_smoothness_6mm import prepared, setup
from test_cohort_smoothness import add_run
import build_afni6_inputs as cohort
import prepare_afni6_l2 as l2


def test_launcher_logs_both_even_when_activation_fails(tmp_path):
    script = cohort.wave.ev.PROJECT_ROOT / "code/start_afni6.sh"
    put(tmp_path / "code/run_logged.sh", 'echo "$@" >> calls\n[[ "$2" == cohort-* ]]\n')
    shutil.copyfile(script, tmp_path / "code" / script.name)
    result = subprocess.run(["bash", "code/start_afni6.sh"], cwd=tmp_path)
    assert result.returncode != 0
    first, second = (tmp_path / "calls").read_text().splitlines()
    assert all("--include-full-log --publish --" in args for args in [first, second])
    assert "wave2-afni6-l1-" in first and "--launch --prepare-l2" in first
    assert "cohort-afni6-inputs-" in second and "build_afni6_inputs.py" in second


def test_december_exact_identity_not_just_count(tmp_path):
    path = tmp_path / cohort.wave.FINISH / "qc/run_qc.tsv"
    rows = ["subject\tsession\ttask\trun"]
    for spec in cohort.wave.SPECS:
        for task in ["doors", "socialdoors", "ugr"]:
            rows.append(f"{spec[:5]}\t02\t{task}\t1")
        if spec.endswith(":2"):
            rows.append(f"{spec[:5]}\t02\tugr\t2")
    put(path, "\n".join(rows))
    assert len(cohort.december_keys(tmp_path)) == 19
    put(path, "\n".join(rows).replace("11085\t02\tugr\t2", "11177\t02\tugr\t2"))
    with pytest.raises(ValueError, match="exact 19"):
        cohort.december_keys(tmp_path)


def test_reuse_historical_and_add_only_new_runs(prepared, monkeypatch):
    args, (_, bold, _) = prepared
    root = args.project
    monkeypatch.setenv("TEST_FWHM", "5.37")
    assert cohort.smooth.plan(args) == 0
    args.output.rename(root / cohort.wave.EVALUATION)
    args.output = root / cohort.wave.EVALUATION
    assert cohort.smooth.run(args) == 0
    monkeypatch.delenv("TEST_FWHM")
    add_run(root, session="02")
    excluded = root.parent / "excluded"
    (excluded / "Smith-SRA-10002").mkdir()
    add_run(root, subject="10002")
    new = {("10001", "02", "ugr", "1")}
    cohort.build(root, excluded, 2, new)
    path = root / cohort.REGISTRY / "inputs.tsv"
    old, recent = cohort.measure.read_tsv(path)
    assert old["source"] == "historical" and old["outside_band"] == "TRUE"
    assert recent["source"] == "wave2" and recent["outside_band"] == "FALSE"
    assert all(r["feat_smoothing_mm"] == "0" for r in (old, recent))
    outputs = [Path(r["bold"]) for r in (old, recent)]
    stamps = [p.stat().st_mtime_ns for p in outputs]
    cohort.build(root, excluded, 2, new)
    assert [p.stat().st_mtime_ns for p in outputs] == stamps
    complete = path.read_bytes()
    bold.write_bytes(b"changed")
    with pytest.raises(ValueError, match="failures"):
        cohort.build(root, excluded, 2, new)
    assert path.read_bytes() == complete
    assert [p.stat().st_mtime_ns for p in outputs] == stamps


def test_never_omit_or_double_count_a_run():
    row = dict(subject="10001", session="02", task="doors", run="1", status="ready")
    key = cohort.audit.key(row)
    prior = {key: dict(row, evaluation_action="smooth")}
    with pytest.raises(ValueError, match="overlapping"):
        cohort.reconcile([row], prior, {key})
    with pytest.raises(ValueError, match="missing"):
        cohort.reconcile([], prior, set())
    with pytest.raises(ValueError, match="additions"):
        cohort.reconcile([row], {}, set())
    with pytest.raises(ValueError, match="ambiguous"):
        cohort.reconcile([dict(row, status="unavailable")], prior, set())


def test_real_l2_templates_only_verified_sm0_pairs(tmp_path):
    runs = []
    for repo, task, model in (("ugr", "ugr", 3), ("socdoors", "socialdoors", 1)):
        source = Path(os.environ.get(f"RF1_TEST_{repo.upper()}", cohort.wave.ev.PROJECT_ROOT.parent / f"rf1-sra-{repo}"))
        if not source.is_dir():
            pytest.skip("Optional sibling templates unavailable")
        dest = tmp_path / repo
        template = f"templates/L2_task-{task}_model-{model}_type-act.fsf"
        (dest / "templates").mkdir(parents=True)
        shutil.copyfile(source / template, dest / template)
    for spec in cohort.wave.SPECS:
        sub = spec[:5]
        for task in ("ugr", "socialdoors", "doors"):
            model = 3 if task == "ugr" else 1
            root = tmp_path / ("ugr" if model == 3 else "socdoors")
            for i in range(1, 1 + (int(spec[-1]) if model == 3 else 1)):
                folder = root / f"derivatives/{cohort.wave.VARIANT}/sub-{sub}/ses-02"
                out = folder / f"L1_task-{task}_ses-02_model-{model}_type-act_run-{i}_sm-0.feat"
                put(out / "stats/dof", "100")
                runs.append(dict(key=f"{sub}-{task}-{i}", task=task, subject=sub, session="02",
                                 run=str(i), root=str(root), output=str(out)))
    l2.stage(tmp_path, runs, cohort.wave.VARIANT)
    plan = json.loads((tmp_path / "l2-preflight/plan.json").read_text())
    assert len(plan["pairs"]) == 9 and len(plan["single_ugr"]) == 1 and not plan["fitted"]
    assert plan["single_ugr"][0]["key"] == "11177-ugr-1"
    for pair in plan["pairs"]:
        text = Path(pair["rendered"]).read_text()
        assert "set fmri(smooth) 0\n" in text and "_sm-5" not in text
        assert pair["inputs"][0] in text and pair["inputs"][1] in text
        if pair["task"] == "socialdoors":
            assert "task-socialdoors" in pair["inputs"][0] and "task-doors" in pair["inputs"][1]
        else:
            assert "run-1" in pair["inputs"][0] and "run-2" in pair["inputs"][1]
    assert not list(tmp_path.rglob("*.gfeat"))
    runs[0]["output"] = runs[0]["output"].replace("_sm-0", "_sm-5")
    with pytest.raises(ValueError, match="outside AFNI"):
        l2.stage(tmp_path, runs, cohort.wave.VARIANT)
