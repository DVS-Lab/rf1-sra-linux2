import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import plan_source_intake as plan


def put(path, value=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)


class IntakeTests(unittest.TestCase):
    def setup_tree(self, root):
        project, source, excluded = root / "project", root / "source", root / "excluded"
        for p in (project / "bids", source, excluded):
            p.mkdir(parents=True)
        manifest = root / "manifest.tsv"
        manifest.write_text("subject\tsession\tstatus\tsource_relative\trequired_runs\treason\n")
        return project, source, excluded, manifest

    def dicom(self, source, sub, ses="01"):
        put(plan.source_scan_dir(source, sub if ses == "01" else sub + "-2") / "1-scan/x/DICOM/files/a.dcm")

    def test_new_sessions_existing_and_baseline_guard(self):
        with tempfile.TemporaryDirectory() as d:
            project, source, excluded, manifest = self.setup_tree(Path(d))
            for sub, ses in (("10001", "01"), ("10001", "02"), ("10002", "02"), ("10003", "01")):
                self.dicom(source, sub, ses)
            (project / "bids/sub-10001/ses-01").mkdir(parents=True)
            put(project / "bids/.heudiconv/10001/ses-01/info/dicominfo_ses-01.tsv")
            (excluded / "Smith-SRA-10003").mkdir()
            report = plan.collect(project, source, excluded, manifest)
            actual = {(r["subject"], r["session"]): r["status"] for r in report["sessions"]}
            self.assertEqual(actual, {("10001", "01"): "existing_bids_not_revalidated",
                                      ("10001", "02"): "new_session_candidate",
                                      ("10002", "02"): "baseline_metadata_needed_first"})
            self.assertEqual(report["excluded_production_subjects"], 1)

    def test_special_layouts_unknown_names_and_empty_download(self):
        with tempfile.TemporaryDirectory() as d:
            project, source, excluded, manifest = self.setup_tree(Path(d))
            for sub in ("11891", "12018"):
                self.dicom(source, sub)
            (source / "Smith-SRA-12080").mkdir()
            (source / "Smith-SRA-12081-3").mkdir()
            (excluded / "private-unmatched").mkdir()
            report = plan.collect(project, source, excluded, manifest)
            self.assertEqual([r["status"] for r in report["sessions"]].count("new_session_candidate"), 2)
            self.assertEqual(report["sessions"][-1]["status"], "source_layout_or_download_review")
            self.assertEqual(len(report["unmatched_source_folders"]), 1)
            self.assertEqual(len(report["unmatched_exclusion_folders"]), 1)

    def test_supplemental_not_assigned_new_session(self):
        with tempfile.TemporaryDirectory() as d:
            project, source, excluded, manifest = self.setup_tree(Path(d))
            manifest.write_text(manifest.read_text() + "11116\t02\tactive\tSmith-SRA-11116-2-socialdoors/inner\tdoors:1\treviewed\n")
            put(source / "Smith-SRA-11116-2-socialdoors/inner/scans/a.dcm")
            report = plan.collect(project, source, excluded, manifest)
            self.assertEqual(len(report["supplemental_without_base"]), 1)
            self.assertEqual(report["sessions"], [])
            self.dicom(source, "11116", "02")
            report = plan.collect(project, source, excluded, manifest)
            self.assertEqual(report["supplemental_without_base"], [])
            self.assertEqual(report["sessions"][0]["session"], "02")
            manifest.write_text(manifest.read_text().replace("active", "paused"))
            self.assertEqual(plan.collect(project, source, excluded, manifest)["sessions"][0]["status"], "supplemental_review")

    def test_missing_root_fails(self):
        with tempfile.TemporaryDirectory() as d:
            project, source, excluded, manifest = self.setup_tree(Path(d))
            with self.assertRaises(ValueError):
                plan.collect(project, source, excluded / "missing", manifest)

    def test_wave2_batch_limits_selection_and_continues_past_holds(self):
        with tempfile.TemporaryDirectory() as d:
            project, source, excluded, manifest = self.setup_tree(Path(d))
            code = project / "code"
            code.mkdir()
            for name in ("run_wave2_intake.sh", "pipeline_common.sh", "plan_source_intake.py",
                         "make_repair_runlists.py", "pipeline_utils.py", "participants.py", "source_layout.py"):
                shutil.copy(plan.ROOT / "code" / name, code)
            env = dict(os.environ, SOURCEDATA_ROOT=str(source), SOURCEDATA_EXCLUSIONS_ROOT=str(excluded),
                       SUPPLEMENTAL_SOURCES_FILE=str(manifest))
            if not shutil.which("flock"):
                put(code / "flock", "#!/bin/sh\nexit 0\n")
                (code / "flock").chmod(0o755)
                env["PATH"] = str(code) + os.pathsep + env["PATH"]
            for sub in ("10001", "10002", "10003", "10004", "10005"):
                self.dicom(source, sub, "02")
                put(project / f"bids/.heudiconv/{sub}/ses-01/info/dicominfo_ses-01.tsv")
            (excluded / "Smith-SRA-10003").mkdir()
            (project / "bids/sub-10004/ses-02").mkdir(parents=True)
            put(code / "prepdata.sh", """echo "$@" >> calls
if [[ $1 == --dry-run ]]; then echo 'Dry run: not converting'; exit 0; fi
[[ $3 != 10001 ]] || exit 1
mkdir -p "bids/sub-$3/ses-$4"
""")
            put(code / "check_bids.sh", 'test "$(cat "$2")" = 10002\n')
            result = subprocess.run(["bash", "code/run_wave2_intake.sh", "--apply", "work/test",
                                     "10001:2", "10002:1", "10003:2", "10004:2", "10006:2"],
                                    cwd=project, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("New BIDS visits verified: 1; held: 3", result.stdout, result)
            self.assertEqual((project / "work/test/bids-passed.txt").read_text(), "10002\n")
            self.assertEqual((project / "calls").read_text().splitlines(),
                             [prefix + "--wave2-ugr-runs " + spec
                              for spec in ("2 10001 02", "1 10002 02")
                              for prefix in ("--dry-run ", "")])

    def test_wave2_guard_refuses_overwrite_and_other_sessions(self):
        script = str(plan.ROOT / "code/prepdata.sh")
        for args in (["--overwrite", "10001", "02"], ["10001", "01"],
                     ["--include-source-excluded", "10001", "02"]):
            result = subprocess.run(["bash", script, "--wave2-ugr-runs", "1", *args],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("Wave 2 intake requires", result.stderr)

    def test_cli_no_input_writes_and_private_paths_not_logged(self):
        with tempfile.TemporaryDirectory() as d:
            project, source, excluded, manifest = self.setup_tree(Path(d))
            self.dicom(source, "10001")
            (source / "private-unknown").mkdir()
            out = project / "work/intake"
            args = ["plan", "--project-root", str(project), "--source-root", str(source),
                    "--exclusions-root", str(excluded), "--manifest", str(manifest), "--private-dir", str(out)]
            with patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(plan.main(), 0)
            self.assertNotIn("private-unknown", printed.getvalue())
            self.assertIn("10001 | 01 | new_session_candidate", printed.getvalue())
            self.assertEqual(list((project / "bids").iterdir()), [])
            self.assertEqual(out.stat().st_mode & 0o777, 0o700)
            with patch.object(sys, "argv", args), self.assertRaises(ValueError):
                plan.main()


if __name__ == "__main__":
    unittest.main()
