#!/usr/bin/env python3
"""Read-only progress and sampled disk budget for the December AFNI6 refits."""
import argparse
from pathlib import Path
import re
import shutil
import subprocess


# Historical activation planning counts, not cohort sizes (docs/afni6-stats.md).
PLAN = {"ugr": (723, 347, 17), "socdoors": (738, 367, 4),
        "trust": (647, 304, 18), "sharedreward": (655, 309, 34)}
HISTORY = "fsl-no-tedana-afni6-v1"
DECEMBER = "fsl-wave2-no-tedana-afni6-v1"
TIB = 2 ** 40


def products(folder, family, level, contrasts):
    """Only sample activation, never PPI, partial fits or nested L2 cope directories."""
    model = 3 if family == "ugr" else 1
    tasks = [family]
    if family == "socdoors":
        tasks = ["socialdoors", "doors"] if level == 1 else ["socialdoors"]
    suffix = "smTo-6" if family == "sharedreward" else "sm-5"
    variant = folder.name != "fsl"
    if variant:
        suffix = "sm-0"
    tail = f"run-[12]_{suffix}.feat" if level == 1 else f"{suffix}.gfeat"
    receipt = "no_tedana_success.json" if level == 1 else "no_tedana_l2_success.json"
    last = f"stats/cope{contrasts}.nii.gz" if level == 1 else f"cope{contrasts}.feat/stats/cope1.nii.gz"
    ready, partial = [], 0
    for task in tasks:
        pattern = f"sub-*/ses-*/L{level}_task-{task}_ses-*_model-{model}_type-act_{tail}"
        for p in folder.glob(pattern):
            if p.is_symlink() or not p.is_dir():
                continue
            if (p / last).is_file() and (p / (receipt if variant else "design.fsf")).is_file():
                ready.append(p)
            else:
                partial += 1
    return sorted(ready), partial


def sample(paths):
    # Keep metadata traffic bounded on the active server.
    if len(paths) < 2:
        return []
    indices = sorted({round(i * (len(paths) - 1) / 4) for i in range(5)})
    sizes = []
    for index in indices:
        out = subprocess.run(["du", "-sk", "--", paths[index]], capture_output=True, text=True)
        if out.returncode == 0:
            sizes.append(int(out.stdout.split()[0]) * 1024)
    return sizes


def budget(root):
    outstanding, unknown = 0, []
    for family, (n1, n2, contrasts) in PLAN.items():
        derivatives = root.parent / f"rf1-sra-{family}" / "derivatives"
        for level, planned in enumerate((n1, n2), 1):
            ready, partial = products(derivatives / HISTORY, family, level, contrasts)
            remaining = max(0, planned - len(ready))
            label = f"{family} L{level}"
            print(f"{label}: {len(ready)}/{planned} historical receipts + last cope; "
                  f"{partial} in progress or incomplete", flush=True)
            if not remaining:
                continue
            for source in (HISTORY, DECEMBER, "fsl"):
                if source == DECEMBER and family not in ("ugr", "socdoors"):
                    continue
                paths = ready if source == HISTORY else products(derivatives / source, family, level, contrasts)[0]
                sizes = sample(paths)
                if len(sizes) >= 2:
                    estimate = remaining * max(sizes)
                    outstanding += estimate
                    print(f"  {source}: n={len(sizes)}, max={max(sizes)/2**20:.0f} MiB, "
                          f"remaining estimate={estimate/TIB:.3f} TiB")
                    break
            else:
                unknown.append(label)
    free = shutil.disk_usage(root / "derivatives").free
    print(f"Available now: {free/TIB:.3f} TiB")
    if unknown:
        print("Incomplete estimate; insufficient samples for " + ", ".join(unknown))
    else:
        print(f"Remaining FEAT estimate: {outstanding/TIB:.3f} TiB; "
              f"projected free after FEAT: {(free-outstanding)/TIB:.3f} TiB")
    print("Sample maxima are not upper bounds. Excludes temporary files, staging and other writers. "
          "Receipt counts are not validation.")


def progress(path):
    lines = path.read_text(errors="replace").splitlines()
    for line in lines:
        if line.startswith(("Starting ", "CHECK PASSED:", "CHECK FAILED:", "AFNI6 STATS EXIT:", "PUBLISHED ")) \
                or "exit (including log publication)" in line:
            print(line)
    # Do not publish individual errors, arbitrary paths or private worker logs.
    for level in ("L1", "L2"):
        count = sum(f"{level} FAILED " in line for line in lines)
        print(f"{level} individual failure lines in this launch: {count}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stamp")
    args = parser.parse_args()
    if not re.fullmatch(r"afni6-stats-\d{8}-\d{6}", args.stamp):
        parser.error("Expected afni6-stats-YYYYMMDD-HHMMSS")
    root = Path.cwd()
    progress(root / "logs/runs" / (args.stamp + ".nohup.out"))
    budget(root)
