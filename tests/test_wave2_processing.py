import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import nibabel as nib
import numpy as np

CODE = Path(__file__).resolve().parents[1] / "code"
sys.path.insert(0, str(CODE))
import run_wave2_processing as wave


def put(path, text="1"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Wave2Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.excluded = self.root / "excluded"
        self.excluded.mkdir()
        self.intake = self.root / "work/intake"
        put(self.intake / "bids-passed.txt", "10001\n")
        put(self.intake / "inventory.json", json.dumps({"sessions": [
            {"subject": "10001", "session": "02", "status": "new_session_candidate"}]}))
        self.rel = Path("sub-10001/ses-02/func")
        self.func = self.root / "bids" / self.rel
        for task in ("doors", "socialdoors", "ugr"):
            prefix = f"sub-10001_ses-02_task-{task}_run-1"
            put(self.func / f"{prefix}_events.tsv")
            for echo in range(1, 5):
                for part in ("mag", "phase"):
                    for suffix in ("json", "nii.gz"):
                        put(self.func / f"{prefix}_echo-{echo}_part-{part}_bold.{suffix}")

    def plan(self, *specs):
        return wave.preflight(self.root, self.intake, specs, self.excluded)

    def test_only_exact_passed_and_still_eligible_visits(self):
        self.assertEqual(len(self.plan("10001:1")["10001"]), 3)
        for specs in [("10001:1", "10002:2"), ("10001:1", "10001:1"), ("10001:2",)]:
            with self.assertRaises(ValueError):
                self.plan(*specs)
        (self.excluded / "Smith-SRA-10001").mkdir()
        with self.assertRaises(ValueError):
            self.plan("10001:1")

    def test_scoped_launch_with_stubbed_workers(self):
        code = self.root / "code"
        code.mkdir()
        for name in ("run_warpkit.sh", "run_fmriprep.sh", "print_subjects.py", "pipeline_common.sh",
                     "pipeline_utils.py", "addIntendedFor.py"):
            shutil.copy(CODE / name, code)
        for name in ("warpkit", "mriqc", "fmriprep"):
            put(code / f"{name}.sh", f'echo "{name} $*" >> calls\n')
        for name in ("bids", "warpkit", "mriqc", "fmriprep"):
            put(code / f"check_{name}.sh", "exit 0\n")
        put(code / "make_repair_runlists.py", """
from pathlib import Path
import sys
out = Path(sys.argv[sys.argv.index('--outdir') + 1])
(out / 'wave2_fmriprep-ready.txt').write_bytes(Path(sys.argv[2]).read_bytes())
""")
        fmaps = {}
        for ses in ("01", "02"):
            base = self.root / "bids/sub-10001" / f"ses-{ses}"
            prefix = f"sub-10001_ses-{ses}"
            fmaps[ses] = base / f"fmap/{prefix}_acq-doors_run-1_fieldmap.json"
            put(fmaps[ses], "{}")
            put(base / f"func/{prefix}_task-doors_run-1_echo-1_part-mag_bold.nii.gz")
        runs = self.plan("10001:1")
        with patch.object(wave, "verify_products") as verify:
            wave.process(self.root, self.intake, runs, self.excluded)
            verify.assert_called_once_with(self.root, runs)
        self.assertCountEqual((self.root / "calls").read_text().splitlines(), [
            "warpkit 10001 02 doors 1", "warpkit 10001 02 socialdoors 1",
            "warpkit 10001 02 ugr 1", "mriqc 10001 02", "fmriprep --wave2-func 10001"])
        self.assertEqual(fmaps["01"].read_text(), "{}")
        self.assertIn("IntendedFor", json.loads(fmaps["02"].read_text()))

    def test_extra_visit_requires_an_independent_pass_list(self):
        extra = self.root / "work/extra"
        put(extra / "inventory.json", (self.intake / "inventory.json").read_text().replace("10001", "10002"))
        put(extra / "bids-passed.txt", "10002\n")
        for p in self.func.iterdir():
            put(Path(str(p).replace("sub-10001", "sub-10002")))
        args = [self.root, self.intake, ["10001:1"]]
        runs = wave.plan_batch(*args, [extra, "10002:1"], self.excluded)
        self.assertEqual(set(runs), {"10001", "10002"})
        with self.assertRaisesRegex(ValueError, "Duplicate visit"):
            wave.plan_batch(*args, [self.intake, "10001:1"], self.excluded)
        put(extra / "bids-passed.txt", "10002\n10003\n")
        with self.assertRaisesRegex(ValueError, "bids-passed"):
            wave.plan_batch(*args, [extra, "10002:1"], self.excluded)

    def test_wave2_does_not_override_reserved_sessions(self):
        filters = json.loads((CODE / "fmriprep_config.json").read_text())
        for key in ("bold", "sbref"):
            self.assertNotIn("session", filters[key])
            self.assertEqual(filters[key]["part"], [None, "mag"])

    def test_wave2_launch_requires_checked_database(self):
        code = self.root / "code"
        code.mkdir()
        for name in ("fmriprep.sh", "pipeline_common.sh", "index_wave2_fmriprep.py"):
            shutil.copy(CODE / name, code)
        common = code / "pipeline_common.sh"
        common.write_text(common.read_text().replace("/ZPOOL/data/tools", str(self.root / "tools")))
        put(self.root / "tools/fmriprep-25.2.5.simg")
        put(self.root / "tools/licenses/fs_license.txt")
        put(self.root / "bids/sub-10001/ses-01/anat/sub-10001_ses-01_T1w.nii.gz")
        put(code / "check_pipeline_state.py", "from pathlib import Path\nraise SystemExit(not Path('done').exists())")
        put(code / "date", "#!/bin/sh\necho 1\n")
        put(code / "realpath", '#!/bin/sh\necho "$2"\n')
        put(code / "apptainer", """#!/bin/bash
set -eu
if [[ $1 == exec ]]; then
  [[ $* == *'/base/code/index_wave2_fmriprep.py 10001 /scratch/index.'* ]] || exit 10
  [[ $FAIL_INDEX == 0 ]] || exit 42
  index="${!#}"
  echo "$index" > db
  touch "$SCRATCH_ROOT/$(whoami)/fmriprep-sub-10001-wave2-index-v1/${index##*/}/layout_index.sqlite"
else
  [[ $* == *"--bids-database-dir $(cat db)"* ]] || exit 11
  [[ $* == *"--bids-filter-file /base/code/fmriprep_config.json"* ]] || exit 12
  touch done
fi
""")
        for name in ("date", "realpath", "apptainer"):
            (code / name).chmod(0o755)
        for failure, status in (("1", 42), ("0", 0)):
            env = dict(os.environ, PATH=f"{code}:{os.environ['PATH']}",
                       SCRATCH_ROOT=str(self.root), FAIL_INDEX=failure)
            result = subprocess.run(["bash", "code/fmriprep.sh", "--wave2-func", "10001"],
                                    env=env, cwd=self.root, capture_output=True, text=True)
            self.assertEqual(result.returncode, status, result)
            self.assertEqual((self.root / "done").exists(), status == 0)

    def test_products_reject_missing_echo_and_short_confounds(self):
        stem = self.plan("10001:1")["10001"][0]
        runs = {"10001": [stem]}
        func = self.root / "derivatives/fmriprep" / self.rel
        func.mkdir(parents=True)
        image = nib.Nifti1Image(np.zeros((2, 2, 2, 3)), np.eye(4))
        nib.save(image, self.func / f"{stem}_echo-1_part-mag_bold.nii.gz")
        nib.save(image, func / f"{stem}_part-mag_space-MNI152NLin6Asym_desc-preproc_bold.nii.gz")
        put(wave.iqm(self.root, "10001", stem), '{"tsnr":100}')
        for e in range(1, 5):
            echo = func / f"{stem}_echo-{e}_part-mag_desc-preproc_bold.nii.gz"
            nib.save(image, echo)
        tsv = func / f"{stem}_part-mag_desc-confounds_timeseries.tsv"
        put(tsv, "a\n1\n2\n3\n")
        wave.verify_products(self.root, runs)
        put(tsv, "a\n1\n2\n")
        with self.assertRaises(ValueError):
            wave.verify_products(self.root, runs)
        echo.unlink()
        with self.assertRaises(FileNotFoundError):
            wave.verify_products(self.root, runs)
