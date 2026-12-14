import json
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

    def test_wave2_filter_keeps_anatomy_and_magnitude_rules(self):
        original = json.loads((CODE / "fmriprep_config.json").read_text())
        for key in ("bold", "sbref"):
            original[key]["session"] = "02"
        self.assertEqual(original, json.loads((CODE / "fmriprep_wave2_func.json").read_text()))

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
