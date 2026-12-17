"""Read-only review of the single incomplete December Trust model-1 input."""
import csv
import hashlib
import json
from pathlib import Path
import re
import sys


KEY = ("11201", "01", "trust", "1")
STEM = "sub-11201_ses-01_task-trust_run-1"
EVENTS_SHA = "dd13f37f2ca2661b310cc470e0467585051bec0352cbd96f4bfe7066114968d1"
MISSING = "outcome_stranger_recip"
REASON = f"Trust model 1 not estimable: no {MISSING} (EV9; COPEs 9, 10, 12)"


def check_model(root):
    """Recognize only the reviewed events and the matching activation design."""
    events = root / "bids/sub-11201/ses-01/func" / f"{STEM}_events.tsv"
    content = events.read_bytes()
    if hashlib.sha256(content).hexdigest() != EVENTS_SHA:
        raise ValueError("11201 Trust events changed; review before applying any model hold")
    template = root.parent / "rf1-sra-trust/templates/L1_task-trust_model-1_type-act.fsf"
    text = template.read_text()
    labels = {r["trial_type"] for r in csv.DictReader(content.decode().splitlines(), delimiter="\t")}
    weights = re.findall(r"^set fmri\(con_real(\d+)\.9\)\s+(\S+)", text, re.M)
    if (MISSING in labels or f'set fmri(custom9) "EVDIR_{MISSING}.txt"' not in text.splitlines()
            or sorted(int(i) for i, _ in weights) != list(range(1, 19))
            or {int(i) for i, v in weights if float(v)} != {9, 10, 12}):
        raise ValueError("Trust model-1 EV9 or intended contrasts changed; review required")
    return REASON


def check_original(root):
    """Explain the original failure without reopening the frozen batch or fitting."""
    reason = check_model(root)
    state = root / "derivatives/afni6-stats-v1/trust"
    log = (state / "logs" / f"{STEM}.ev.log").read_text()
    errors = [line for line in log.splitlines() if line.startswith("ERROR:")]
    expected = f"ERROR: scientifically required non-miss EV categories are absent: {MISSING}"
    if set(errors) != {expected}:
        raise ValueError("Unexpected original EV error; inspect the private run log")
    status = json.loads((state / "l1-status.json").read_text())
    if not status["launched"] or status["failed"] != [list(KEY)]:
        raise ValueError("Original Trust failure list differs; review separately")
    with (root / "qc/trust_analysis/run_eligibility.tsv").open(newline="") as stream:
        roster = [Path(r["events_path"]).name.removesuffix("_events.tsv")
                  for r in csv.DictReader(stream, delimiter="\t")
                  if r["structural_status"] == "pass" and r["source_excluded"] == "false"]
    fitted = [job["key"] for job in status["runs"]]
    if (len(roster) != 647 or len(set(roster)) != 647 or sorted(roster) != sorted(fitted + [STEM])
            or STEM.replace("run-1", "run-2") in roster):
        raise ValueError("Trust structural roster and original L1 status do not reconcile")
    print(f"{STEM}: {reason}")
    print("CHECK PASSED: 647 structural inputs = 646 recorded L1 successes + 1 model limitation.")
    print("No Trust run 2 for this visit. No fitting, status edits or exclusion changes.")


if __name__ == "__main__":
    try:
        check_original(Path.cwd())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"CHECK FAILED: {exc}")
