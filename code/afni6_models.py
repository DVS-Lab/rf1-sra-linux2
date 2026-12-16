"""Extra model contracts for the Trust and phase-resolved Shared Reward refits."""
from functools import lru_cache
import importlib.util
from pathlib import Path
import re

import nibabel as nib
import numpy as np

import run_no_tedana_l1 as base
from prepare_afni6_l2 import NCOPES
from run_wave2_afni6_l1 import require


TRUST = ["choice_" + p for p in ("computer", "friend", "stranger")]
TRUST += [f"outcome_{p}_{o}" for p in ("computer", "friend", "stranger") for o in ("defect", "recip")]


@lru_cache
def shared(repo):
    # Use the task's actual phase/contrast and empty-neutral policy.
    script = Path(repo) / "code/phase_resolved_activation.py"
    spec = importlib.util.spec_from_file_location("phase_resolved_activation", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, module.contract()[1]


def additional_evs(state, key, events):
    sub, ses, task, run = key
    directory = state / f"derivatives/fsl/EVfiles/sub-{sub}/ses-{ses}/{task}"
    files = sorted(directory.glob(f"run-{run}_*.txt"))
    require(files, f"Missing {task} EVs")
    if task == "trust":
        rows = base.audit.read_tsv(events)[1]
        for label in TRUST + ["missed_trial"]:
            path = directory / f"run-{run}_{label}.txt"
            expected = [[float(r["onset"]), float(r["duration"]), 1.] for r in rows if r["trial_type"] == label]
            if not expected and label == "missed_trial":
                require(not path.exists(), "Unexpected Trust missed trials")
                files.append(path)  # freeze absence too
                continue
            data = np.loadtxt(path, ndmin=2)
            require(expected and data.shape == (len(expected), 3) and np.allclose(data, expected, rtol=0, atol=1e-6),
                    f"Trust EV timing/count mismatch: {label}")
    return files


def phase_paths(job):
    sub, ses, task, run = base.audit.key(job)
    return dict(bold=Path(job["bold"]), confounds=Path(job["confounds"]), events=Path(job["events"]),
                ev=Path(job["ev_root"]) / f"sub-{sub}/ses-{ses}/{task}/run-{run}", feat=Path(job["output"]))


def additional_design(fsf, job):
    task = job["task"]
    x = base.feat_matrix(fsf.with_suffix(".mat"))
    c = base.feat_matrix(fsf.with_suffix(".con"))
    width = 14 if task == "sharedreward" else 10
    require(x.shape == (job["nvol"], width + len(job["columns"])) and c.shape == (NCOPES[task], x.shape[1]),
            f"Unexpected {task} design/contrast dimensions: {x.shape}, {c.shape}")
    paths = phase_paths(job)
    if task == "sharedreward":
        sr, contrasts = shared(job["root"])
        sr.check_rendered(fsf, paths, contrasts)
        primary = [(i - 1, vector) for i, _, vector in contrasts if not vector[6:9].any()]
        c = c[[i for i, _ in primary]]
        require(np.allclose(c[:, :width], [v for _, v in primary], atol=1e-6, rtol=0),
                "Altered non-neutral Shared Reward contrast")
    else:
        text = fsf.read_text()
        for i, label in enumerate(TRUST + ["missed_trial"], 1):
            path = f"{paths['ev']}_{label}.txt"
            require(f'set fmri(custom{i}) "{path}"' in text.splitlines(), f"Wrong Trust EV: {i}")
            shape = 3 if Path(path).exists() else 10
            require(re.search(rf"^set fmri\(shape{i}\)\s+{shape}\s*$", text, re.M), f"Wrong Trust EV shape: {i}")
    rank = int(np.linalg.matrix_rank(np.column_stack([np.ones(len(x)), x])))
    require(rank < len(x) and np.all(c[:, width:] == 0) and np.all(np.any(c, axis=1))
            and np.allclose(c @ np.linalg.pinv(x) @ x, c, rtol=0, atol=1e-5),
            f"Non-estimable {task} primary contrast or no residual degrees of freedom")
    return dict(design_columns=x.shape[1], design_rank=int(np.linalg.matrix_rank(x)),
                rank_with_intercept=rank, residual_dof_unwhitened=len(x) - rank)


def additional_outputs(job, *, check_maps=False):
    status, missing = base.audit.feat_evidence(Path(job["output"]), expected_contrasts=NCOPES[job["task"]])
    require(status == "files_present", f"Missing products: {missing}")
    if check_maps and job["task"] == "sharedreward":
        sr, contrasts = shared(job["root"])
        sr.check_l1(phase_paths(job), contrasts, nib.load(job["bold"]))
