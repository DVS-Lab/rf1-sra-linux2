"""Only the four reviewed Wave 2 runs can enter the add-on batch."""
import json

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
