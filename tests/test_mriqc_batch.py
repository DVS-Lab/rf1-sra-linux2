"""Exercise live controls through the production shell entry point, without Apptainer."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import time

import pytest


CODE = Path(__file__).resolve().parents[1] / "code"
# Gate each simulated participant *after* the real command-line and exclusion checks.
WORKER = """
import os
from pathlib import Path
import sys
import time

action, sub, ses, *options = sys.argv[1:]
assert action == "participant"
if options == ["--dry-run"]:
    print("preview worker")
    sys.exit(0)
assert not options
key = sub + "-" + ses
with open(key + ".started", "x") as f:
    f.write(str(os.getpid()))
for attempt in range(1200):
    if Path("release-all").exists() or Path(key + ".release").exists():
        break
    time.sleep(0.05)
else:
    raise RuntimeError("Simulated worker timed out")
Path(key + ".finished").touch()
sys.exit(7 if Path(key + ".fail").exists() else 0)
"""


def wait_for(predicate):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    pytest.fail(f"Timed out waiting for {predicate}")


@pytest.fixture
def batch(tmp_path):
    code = tmp_path / "code"
    code.mkdir()
    for name in (
        "run_mriqc.sh",
        "mriqc_batch.py",
        "pipeline_common.sh",
        "mriqc.sh",
        "print_subjects.py",
        "pipeline_utils.py",
    ):
        shutil.copy2(CODE / name, code / name)
    (code / "mriqc26.py").write_text(WORKER)
    policy = tmp_path / "policy"
    (policy / "Smith-SRA-00004").mkdir(parents=True)
    for sub in ("00001", "00002", "00003", "00004"):
        for ses in ("01",) if sub == "00003" else ("01", "02"):
            (tmp_path / f"bids/sub-{sub}/ses-{ses}").mkdir(parents=True)
    (tmp_path / "ids").write_text("sub-00001\n00002\n00003\n00004\n00001 # duplicate\n")
    env = dict(
        os.environ,
        SOURCEDATA_EXCLUSIONS_ROOT=str(policy),
        RF1_INCLUDE_SOURCE_EXCLUDED="0",
        PYTHONDONTWRITEBYTECODE="1",
    )
    opts = dict(cwd=tmp_path, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    cmd = ["bash", "code/run_mriqc.sh"]
    batches = []

    def start(*args):
        child = subprocess.Popen([*cmd, *args], **opts)
        batches.append(child)
        return child

    def call(*args, expect=0):
        p = subprocess.run([*cmd, *args], **opts, timeout=12)
        assert p.returncode == expect, p.stdout
        return p.stdout

    try:
        yield start, call
    finally:
        (tmp_path / "release-all").touch()
        for child in batches:
            child.wait(timeout=15)


def test_resize_running_visits_and_propagate_failures(batch, tmp_path):
    start, call = batch
    p = start("--jobs", "1", "--sublist", "ids")

    def started():
        return sorted(path.stem for path in tmp_path.glob("*.started"))

    wait_for(lambda: started() == ["00001-01"])
    first = (tmp_path / "00001-01.started").read_text()
    assert "limit=1 active=1 queued=4" in call("--status")
    assert "limit=3" in call("--set-jobs", "3")
    wait_for(lambda: len(started()) == 3)
    assert started() == ["00001-01", "00001-02", "00002-01"]
    assert "limit=1 active=3 queued=2" in call("--set-jobs", "1")
    for bad in ("0", "-2", "1.5", "bad"):
        call("--set-jobs", bad, expect=2)
    call("--set-jobs", "4", "--jobs", "5", expect=2)
    assert "limit=1 active=3" in call("--status")
    for key in ("00001-02", "00002-01"):
        (tmp_path / f"{key}.release").touch()
    wait_for(lambda: "active=1 queued=2 passed=2" in call("--status"))
    assert len(started()) == 3
    assert (tmp_path / "00001-01.started").read_text() == first
    assert not (tmp_path / "00001-01.finished").exists()

    (tmp_path / "00001-01.release").touch()
    wait_for(lambda: (tmp_path / "00002-02.started").exists())
    (tmp_path / "00002-02.fail").touch()
    (tmp_path / "00002-02.release").touch()
    wait_for(lambda: (tmp_path / "00003-01.started").exists())
    assert "active=1 queued=0 passed=3 failed=1" in call("--status")
    (tmp_path / "00003-01.release").touch()
    output = p.communicate(timeout=10)[0]
    assert p.returncode == 1, output
    assert "passed=4 failed=1" in output
    assert "limit changed from 3 to 1" in output
    assert output.count("Launching MRIQC") == 5
    assert len(list(tmp_path.glob("*.finished"))) == 5
    assert "No matching" in call("--status", expect=2)
    assert "No matching" in call("--set-jobs", "3", expect=2)


def test_limit_is_scoped_to_one_live_batch(batch, tmp_path):
    start, call = batch
    (tmp_path / "one").write_text("00001\n")
    (tmp_path / "two").write_text("00002\n")
    first = start("--sublist", "one", "--jobs", "1")
    wait_for(lambda: (tmp_path / "00001-01.started").exists())
    key = re.search(r"MRIQC batch (\S+)", call("--status"))[1]
    second = start("--sublist", "two")
    wait_for(lambda: (tmp_path / "00002-02.started").exists())
    assert call("--status").count("MRIQC batch") == 2
    assert "Multiple batches" in call("--set-jobs", "2", expect=2)
    call("--set-jobs", "2", "--batch", "missing", expect=2)
    assert "limit=1 active=1" in call("--status", "--batch", key)
    assert "limit=2" in call("--set-jobs", "2", "--batch", key)
    wait_for(lambda: (tmp_path / "00001-02.started").exists())
    assert "limit=8 active=2" in call("--status")
    (tmp_path / "release-all").touch()
    for p in (first, second):
        output = p.communicate(timeout=10)[0]
        assert p.returncode == 0 and "passed=2 failed=0" in output, output
    call("--set-jobs", "9", "--batch", key, expect=2)


def test_preview_does_not_register_or_change_a_batch(batch, tmp_path):
    start, call = batch
    call("--sublist", "ids", "--jobs", "0", expect=2)
    assert call("--sublist", "ids", "--dry-run").count("preview worker") == 5
    assert not list(tmp_path.glob("*.started"))
    call("--status", expect=2)
    call("--set-jobs", "2", "--dry-run", expect=2)
    assert not (tmp_path / "derivatives").exists()
