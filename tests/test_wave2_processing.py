from contextlib import redirect_stdout
import io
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

    def test_finish_only_uses_acquired_runs_and_never_overwrites(self):
        runs = self.plan("10001:1")
        staged = self.intake / "qc/run_qc.tsv"
        for complete in (False, True):
            if complete:
                for task in ("doors", "socialdoors", "ugr"):
                    for path in wave.tedana_expected_outputs(self.root / "derivatives",
                                                             "10001", "02", task, "1"):
                        put(path)
            with patch.object(wave, "verify_products") as verify, patch.object(wave, "run_stage") as stage, \
                    patch.object(wave, "check_staged_qc") as check:
                wave.finish(self.root, self.intake, runs, self.excluded)
                verify.assert_called_once_with(self.root, runs)
                check.assert_called_once_with(self.root, self.intake, runs, self.excluded)
            calls = [call.args for call in stage.call_args_list]
            scripts = [args[2] for args in calls]
            self.assertEqual(scripts.count("code/run_tedana.sh"), int(not complete))
            self.assertEqual(scripts[:2], ["code/fmriprep_geometry.py"] * 2)
            self.assertEqual(calls[-1][2:4], ("code/build_run_qc.py", "build"))
            self.assertNotIn("code/run_fmriprep.sh", scripts)
            self.assertEqual([args[-1] for args in calls if args[2] == "code/genTedanaConfounds.py"],
                             ["--preserve-existing", "--check"])
            for args in calls:
                self.assertNotIn("--overwrite", args)
                if "--sublist" in args:
                    self.assertEqual(args[args.index("--session") + 1], "02")
                if "--expected-runs" in args:
                    self.assertEqual(args[args.index("--expected-runs") + 1], "3")
                if "--output-dir" in args:
                    self.assertEqual(args[args.index("--output-dir") + 1], staged.parent)
    def test_visit_flags_separate_from_completeness(self):
        runs = self.plan("10001:1")
        rows = [dict(subject="10001", session="02", task=task, run="1", qc_complete=True,
                     imaging_qc_outlier=True, outlier_reasons="fd_mean", fd_mean=.4,
                     tsnr=32., brain_coverage_pct=99.) for task in ("doors", "socialdoors", "ugr")]
        log = io.StringIO()
        with redirect_stdout(log):
            wave.summarize_qc(rows + [dict(rows[0], subject="10002", qc_complete=False),
                                      dict(rows[1], session="01", qc_complete=False)], runs)
        self.assertIn("3 flagged (not exclusions)", log.getvalue())
        self.assertIn("doors: reference runs 1/2 (FD/tSNR flags provisional)", log.getvalue())
        self.assertIn("socialdoors: reference runs 1/1", log.getvalue())
        for bad in (rows[:-1], rows + rows[:1], rows[:-1] + [dict(rows[-1], task="trust")],
                    rows[:-1] + [dict(rows[-1], qc_complete=False)]):
            with self.assertRaises(ValueError):
                wave.summarize_qc(bad, runs)

    def test_migration_requires_unique_legacy_metrics_and_never_substitutes(self):
        row = dict(subject="10002", session="01", task="ugr", run="1", qc_complete=False,
                   missing_metrics="fd_mean:missing_mriqc_json;tsnr:missing_mriqc_json",
                   bids_bold="bids/sub-10002/ses-01/func/sub-10002_ses-01_task-ugr_run-1_echo-2_part-mag_bold.nii.gz")
        old = self.root / "derivatives/mriqc"
        flat = wave.mriqc26.products(self.root / row["bids_bold"], self.root / "bids", old)[2]
        with self.assertRaisesRegex(ValueError, "without confirmed legacy"):
            wave.check_migration(self.root, [row])
        put(flat, '{"fd_mean":0.2,"tsnr":30}')
        original = dict(row)
        wave.check_migration(self.root, [row])
        self.assertEqual(row, original)
        with self.assertRaisesRegex(ValueError, "beyond missing"):
            wave.check_migration(self.root, [dict(row, missing_metrics="brain_coverage_pct:missing")])
        put(old / "other" / flat.name, flat.read_text())
        with self.assertRaisesRegex(ValueError, "without confirmed legacy"):
            wave.check_migration(self.root, [row])

    def test_saved_qc_mode_never_launches_workers(self):
        out = self.root / "work/wave2-finish-test"
        argv = ["wave", "--check-qc", str(out), str(self.intake), "10001:1"]
        mask = os.umask(0)
        self.addCleanup(os.umask, mask)
        with patch.object(sys, "argv", argv), patch.object(wave, "PROJECT_ROOT", self.root), \
                patch.dict(os.environ, SOURCEDATA_EXCLUSIONS_ROOT=str(self.excluded)), \
                patch.object(wave, "verify_products") as verify, patch.object(wave, "run_stage") as stage, \
                patch.object(wave, "check_staged_qc") as check:
            wave.main()
            stage.assert_not_called()
            verify.assert_called_once()
            check.assert_called_once_with(self.root, out.resolve(), self.plan("10001:1"), self.excluded)
            argv[2] = str(self.root / "qc")
            with self.assertRaises(SystemExit):
                wave.main()
            check.assert_called_once()

    def test_finish_rejects_partial_and_unexpected_results_before_launch(self):
        runs = self.plan("10001:1")
        directory = self.root / "derivatives/tedana/sub-10001/ses-02"
        put(directory / "sub-10001_ses-02_task-ugr_run-1_desc-ICA_mixing.tsv")
        with patch.object(wave, "verify_products"), patch.object(wave, "run_stage") as stage:
            with self.assertRaisesRegex(ValueError, "incomplete TEDANA"):
                wave.finish(self.root, self.intake, runs, self.excluded)
            stage.assert_not_called()
        put(directory / "sub-10001_ses-02_task-ugr_run-2_desc-tedana_metrics.tsv")
        with self.assertRaisesRegex(ValueError, "Unexpected Wave 2"):
            wave.check_resume_state(self.root, runs)

    def test_finish_two_intakes_mixed_progress(self):
        argv = ["wave", "--finish", str(self.intake), "11085:2", "11177:1", "11192:2",
                "11201:2", "--also", str(self.root / "work/extra"), "11128:2"]
        for directory, subjects in ((self.intake, ["11085", "11177", "11192", "11201"]),
                                    (self.root / "work/extra", ["11128"])):
            put(directory / "bids-passed.txt", "\n".join(subjects) + "\n")
            put(directory / "inventory.json", json.dumps({"sessions": [
                {"subject": sub, "session": "02", "status": "new_session_candidate"} for sub in subjects]}))
            for sub in subjects:
                for p in self.func.iterdir():
                    new = str(p).replace("10001", sub)
                    put(Path(new))
                    if sub != "11177" and "task-ugr" in new:
                        put(Path(new.replace("run-1", "run-2")))
        for path in wave.tedana_expected_outputs(self.root / "derivatives", "11085", "02", "doors", "1"):
            put(path)
        mask = os.umask(0)
        self.addCleanup(os.umask, mask)
        with patch.object(sys, "argv", argv), patch.object(wave, "PROJECT_ROOT", self.root), \
                patch.dict(os.environ, SOURCEDATA_EXCLUSIONS_ROOT=str(self.excluded)), \
                patch.object(wave, "verify_products") as verify, patch.object(wave, "run_stage") as stage, \
                patch.object(wave, "check_staged_qc"):
            wave.main()
        runs = verify.call_args.args[1]
        self.assertEqual(len(runs), 5)
        self.assertEqual(sum(map(len, runs.values())), 19)
        self.assertEqual(wave.check_resume_state(self.root, runs), 1)
        calls = [call.args for call in stage.call_args_list]
        self.assertEqual([args[-1] for args in calls if args[2] == "code/run_tedana.sh"], ["5"])
        self.assertEqual([args[args.index("--expected-runs") + 1] for args in calls
                          if "--expected-runs" in args], ["19"] * 3)
