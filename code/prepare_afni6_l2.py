"""Stage, but never fit, AFNI-targeted activation L2 designs from verified L1 jobs."""
from pathlib import Path
import re

import finish_no_tedana as finish
import run_no_tedana_l1 as base


def render_pair(state, first, second):
    sub, ses, task, _ = base.audit.key(first)
    root = Path(first["root"])
    prefix = f"sub-{sub}_ses-{ses}_L2-{task}"
    model = 3 if task == "ugr" else 1
    folder = Path(first["output"]).parent
    template = root / f"templates/L2_task-{task}_model-{model}_type-act.fsf"
    output = folder / f"L2_task-{task}_ses-{ses}_model-{model}_type-act_sm-0.gfeat"
    inputs = [first["output"], second["output"]]
    job = dict(key=prefix, subject=sub, session=ses, task=task, root=str(root),
               input_keys=[first["key"], second["key"]], inputs=inputs, output=str(output),
               rendered=str(state / (prefix + ".fsf")), ncopes=17 if task == "ugr" else 4,
               code=[base.signature(template)])
    # The legacy wrappers infer sm-5 paths. Use the exact verified paths instead.
    text = template.read_text()
    for token, value in (("INPUT1", inputs[0]), ("INPUT2", inputs[1]),
                         ("OUTPUT", str(output.with_suffix(""))),
                         ("set fmri(smooth) 5", "set fmri(smooth) 0")):
        if text.count(token) != 1:
            raise ValueError(f"Unexpected L2 template: {template} ({token})")
        text = text.replace(token, value)
    if re.findall(r"^set fmri\(smooth\)\s+(\S+)", text, re.M) != ["0"]:
        raise ValueError("Unexpected L2 smoothing setting")
    path = Path(job["rendered"])
    if path.exists():
        if path.read_text() != text:
            raise ValueError(f"Conflicting L2 design preserved: {path}")
    else:
        with path.open("x") as handle:
            handle.write(text)
    finish.validate_l2_fsf(path, job)
    job["code"].append(base.signature(path))
    return job


def stage(state, runs, variant):
    folder = state / "l2-preflight"
    folder.mkdir(exist_ok=True)
    indexed = base.audit.indexed(runs)
    pairs, singles = [], []
    for key, run in indexed.items():
        sub, ses, task, number = key
        model = 3 if task == "ugr" else 1
        expected = (Path(run["root"]) / f"derivatives/{variant}/sub-{sub}/ses-{ses}" /
                    f"L1_task-{task}_ses-{ses}_model-{model}_type-act_run-{number}_sm-0.feat")
        if Path(run["output"]) != expected or expected.resolve() != expected:
            raise ValueError(f"{key}: L1 path outside AFNI variant")
        if base.audit.file_state(expected / "stats/dof") != "present":
            raise ValueError(f"{key}: missing L1 residual DOF")
    for sub, ses in sorted({key[:2] for key in indexed}):
        social = indexed[sub, ses, "socialdoors", "1"]
        doors = indexed[sub, ses, "doors", "1"]
        pairs.append(render_pair(folder, social, doors))
        ugr = indexed[sub, ses, "ugr", "1"]
        second = indexed.get((sub, ses, "ugr", "2"))
        if second is None:
            singles.append({"key": ugr["key"], "level": "L1", "input": ugr["output"]})
        else:
            pairs.append(render_pair(folder, ugr, second))
    used = [k for pair in pairs for k in pair["input_keys"]] + [s["key"] for s in singles]
    if sorted(used) != sorted(r["key"] for r in runs):
        raise ValueError("Unexpected unmatched or repeated L1 input")
    base.write_json(folder / "plan.json", dict(pairs=pairs, single_ugr=singles, fitted=False))
    print(f"L2 DESIGNS READY: {len(pairs)} fixed-effects means; {len(singles)} single-run UGR L1 "
          f"inputs carried forward. Not fitted; no Social Doors minus Doors subtraction. {folder}")
