"""Offline native-grid and staging tests. No participant data or external tools."""

import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import nibabel as nib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import deface_flair as df


def image(data, shift=0):
    grid = np.diag([4.0, 4.0, 4.0, 1.0])
    grid[0, 3] = shift
    im = nib.Nifti1Image(data, grid)
    im.header.set_xyzt_units("mm")
    im.set_qform(grid, 1)
    return im


def masks():
    brain = np.zeros((40, 40, 40), np.uint8)
    brain[8:32, 6:29, 8:32] = 1
    keep = np.ones(brain.shape, np.float32)
    keep[10:30, 33:, 5:20] = 0
    keep[10:30, 32, 5:20] = 0.25
    return keep, brain


class DefaceTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.bids = self.root / "bids"
        self.excluded = self.root / "excluded"
        self.excluded.mkdir()
        self.store = self.root / "work/flair-deface"
        self.src = self.put()
        self.before = df.digest(self.src)
        for context in (
            patch.object(df, "BIDS", self.bids),
            patch.object(df, "STORE", self.store),
            patch.dict(
                os.environ, SOURCEDATA_EXCLUSIONS_ROOT=str(self.excluded), PYDEFACE_CMD="pydeface"
            ),
            patch.object(subprocess, "run", side_effect=self.fake),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.launches = 0

    def put(self, sub="12345", ses="01", suffix="FLAIR.nii.gz", root=None):
        base = (root or self.bids) / f"sub-{sub}/ses-{ses}/anat"
        base.mkdir(parents=True, exist_ok=True)
        src = base / f"sub-{sub}_ses-{ses}_{suffix}"
        scan = image(np.full((40, 40, 40), 77, np.int16))
        scan.header.set_slope_inter(2.0, -4.0)
        nib.save(scan, src)
        return src

    def fake(self, args, cwd, **kwargs):
        keep, brain = masks()
        if args[0] == "pydeface":
            self.launches += 1
            self.assertIn("--nocleanup", args)
            nib.save(nib.load(cwd / args[1]), cwd / args[3])
            nib.save(image(keep), cwd / "scan_pydeface_mask.nii.gz")
        elif args[0] == "bet":
            nib.save(image(brain), cwd / "brain_mask.nii.gz")
        else:
            self.fail("unexpected command")

    def invoke(self, *args):
        with patch.object(sys, "argv", ["deface_flair", *map(str, args)]):
            return df.main()

    def test_preview_stage_install_and_resume(self):
        self.assertEqual(self.invoke(), 0)
        self.assertFalse(self.store.exists())
        self.assertEqual(self.invoke("--stage"), 0)
        candidate, receipt = df.paths(self.src.relative_to(self.bids))
        self.assertEqual(df.digest(self.src), self.before)
        self.assertEqual(json.loads(receipt.read_text())["brain_changes"], 0)
        out = nib.load(candidate)
        self.assertTrue(np.array_equal(out.get_fdata(), np.where(masks()[0] < 0.999, 0, 150)))
        self.assertEqual(out.get_data_dtype(), np.dtype("int16"))
        self.assertEqual(self.invoke("--stage"), 0)
        self.assertEqual(self.invoke("--install"), 0)
        self.assertEqual(df.digest(self.src), df.digest(candidate))
        (backup,) = list((self.store / "originals").rglob("*.nii.gz"))
        self.assertEqual(df.digest(backup), self.before)
        self.assertEqual(self.invoke("--install"), 0)
        self.assertEqual(self.invoke("--stage"), 0)
        self.assertEqual(self.launches, 1)

    def test_busy_install_and_partial_stage(self):
        self.invoke("--stage")
        with (self.store.parent / ".wave2-intake.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "active"):
                self.invoke("--install")
        self.put(ses="02")
        with self.assertRaisesRegex(ValueError, "stage first"):
            self.invoke("--install")
        self.assertEqual(df.digest(self.src), self.before)

    def test_bad_backup(self):
        self.invoke("--stage")
        backup = self.store / "originals" / self.before / self.src.relative_to(self.bids)
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b"unrelated")
        self.assertEqual(self.invoke("--install"), 1)
        self.assertEqual(df.digest(self.src), self.before)
        self.assertEqual(backup.read_bytes(), b"unrelated")

    def test_scope(self):
        run = self.put(ses="02", suffix="run-1_FLAIR.nii")
        self.put(ses="02", suffix="acq-high_run-2_FLAIR.nii.gz")
        self.put(suffix="T1w.nii.gz")
        self.put(sub="11234")
        (self.excluded / "Smith-SRA-11234").mkdir()
        self.assertEqual(self.invoke("--stage", "--session", "02", "--jobs", "2"), 0)
        self.assertEqual(self.launches, 2)
        self.assertTrue(df.paths(run.relative_to(self.bids))[0].exists())
        self.assertEqual(self.invoke("--stage"), 0)
        self.assertEqual(self.launches, 3)

    def test_stage_required_and_stale_candidates_rejected(self):
        with self.assertRaises(ValueError):
            self.invoke("--install")
        self.assertEqual(self.invoke("--stage"), 0)
        candidate, _ = df.paths(self.src.relative_to(self.bids))
        candidate.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.invoke("--install")
        self.assertEqual(df.digest(self.src), self.before)

    def test_changed_source(self):
        self.invoke("--stage")
        self.src.write_bytes(b"new scan")
        with self.assertRaises(ValueError):
            self.invoke("--install")
        self.assertEqual(self.src.read_bytes(), b"new scan")

    def test_exclusions_required_and_rechecked(self):
        self.invoke("--stage")
        (self.excluded / "Smith-SRA-12345").mkdir()
        self.assertEqual(self.invoke("--install"), 0)
        self.assertEqual(df.digest(self.src), self.before)
        self.excluded.rename(self.root / "offline")
        with self.assertRaises(ValueError):
            self.invoke("--stage")

    def test_links_and_misnamed_files(self):
        (self.src.parent / "sub-12345_ses-01_run-2_FLAIR.nii.gz").symlink_to(self.src)
        with self.assertRaises(ValueError):
            self.invoke("--stage")
        self.put(sub="12346").rename(self.bids / "sub-12346/ses-01/anat/wrong_FLAIR.nii.gz")
        with self.assertRaises(ValueError):
            self.invoke("--stage", "--subject", "12346")

    def test_converted_file_is_recognized_after_install(self):
        scratch = self.root / "prepdata-sub-12345-ses-02.abc/bids"
        first = self.put(ses="02", root=scratch)
        self.put(ses="02", root=scratch, suffix="run-2_FLAIR.nii.gz")
        self.assertEqual(self.invoke("--conversion", first.parents[1]), 0)
        self.assertNotEqual(df.digest(first), self.before)
        shutil.move(first.parents[1], self.bids / "sub-12345/ses-02")
        self.assertEqual(self.invoke("--stage", "--session", "02"), 0)
        self.assertEqual(self.launches, 2)
        with self.assertRaises(ValueError):
            self.invoke("--conversion", self.src.parents[1])

    def test_missing_output_holds_conversion(self):
        scratch = self.root / "prepdata-sub-12345-ses-01.abc/bids"
        first = self.put(root=scratch)
        original = df.digest(first)
        with patch.object(subprocess, "run", return_value=None):
            self.assertEqual(self.invoke("--conversion", first.parents[1]), 1)
        self.assertEqual(df.digest(first), original)
        self.assertEqual(df.digest(self.src), self.before)

    def test_mask_checks(self):
        keep, brain = masks()
        bad = keep.copy()
        bad[20, 20, 20] = 0
        for mask, b in [
            (image(bad), image(brain)),
            (image(keep, 1.0), image(brain)),
            (image(keep), image(brain * 0)),
            (image(keep * 0 + 1), image(brain)),
            (image(keep * np.nan), image(brain)),
        ]:
            with self.assertRaises(ValueError):
                df.native_output(self.src, mask, b, self.root / "x.nii.gz")


class PrepdataIntegration(unittest.TestCase):
    def test_session_only_installed_after_all_flairs_pass(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            code = root / "code"
            code.mkdir()
            for f in ["prepdata.sh", "deface_flair.py", "deface_flair.sh", "pipeline_common.sh"]:
                shutil.copy(df.ROOT / "code" / f, code)
            common = code / "pipeline_common.sh"
            common.write_text(
                common.read_text().replace('TOOLS_ROOT="/ZPOOL/data/tools"', f'TOOLS_ROOT="{root}"')
            )
            (root / "heudiconv-1.4.0.sif").touch()
            (code / "supplemental_sources.tsv").touch()
            for name in [
                "participants",
                "check_events",
                "check_acquisition",
                "convert_behavior",
                "heuristics_XA30",
            ]:
                (code / (name + ".py")).touch()
            (code / "source_layout.py").write_text("print(0)")
            scan = root / "Smith-SRA-12345-2/Smith-SRA-12345-2/scans/test"
            scan.mkdir(parents=True)
            (scan / "one.dcm").touch()
            src = root / "input.nii.gz"
            nib.save(image(np.full((40, 40, 40), 77, np.int16)), src)
            keep, brain = masks()
            nib.save(image(keep), root / "keep.nii.gz")
            nib.save(image(brain), root / "brain.nii.gz")
            commands = {
                "date": "echo 1",
                "apptainer": """for arg in "$@"; do case "$arg" in *:/out) stage="${arg%:/out}";; esac; done
base="$stage/bids/sub-12345/ses-02/anat"
mkdir -p "$base"
for item in T1w run-1_FLAIR run-2_FLAIR; do
 cp "$FIX/input.nii.gz" "$base/sub-12345_ses-02_$item.nii.gz"
done""",
                "pydeface": """case "$1" in
 *_T1w.nii.gz) cp "$1" "${1%.nii.gz}_defaced.nii.gz";;
 *) test ! -f "$FIX/stop" || exit 5
    cp "$1" "$3"
    cp "$FIX/keep.nii.gz" scan_pydeface_mask.nii.gz;;
esac""",
                "bet": 'cp "$FIX/brain.nii.gz" brain_mask.nii.gz',
            }
            for name, body in commands.items():
                stub = code / name
                stub.write_text("#!/usr/bin/env bash\nset -eu\n" + body + "\n")
                stub.chmod(0o755)
            env = dict(
                os.environ,
                FIX=td,
                PATH=str(code) + ":" + os.environ["PATH"],
                PYDEFACE_CMD=str(code / "pydeface"),
                RF1_ACQUISITION_PYTHON=sys.executable,
                BEHAVIOR_ROOT=td,
                SOURCEDATA_ROOT=td,
                SOURCEDATA_EXCLUSIONS_ROOT=td,
                SCRATCH_ROOT=td,
            )

            def prep(*extra):
                return subprocess.run(
                    ["bash", "code/prepdata.sh", *extra, "12345", "02"],
                    cwd=root,
                    env=env,
                    text=True,
                    capture_output=True,
                )

            visit = root / "bids/sub-12345/ses-02"
            (root / "stop").touch()
            result = prep("--dry-run")
            self.assertEqual(result.returncode, 0, result)
            self.assertFalse((root / "work").exists())
            result = prep()
            self.assertNotEqual(result.returncode, 0, result)
            self.assertIn("HOLD", result.stderr)
            self.assertFalse(visit.exists())
            (root / "stop").unlink()
            result = prep()
            self.assertEqual(result.returncode, 0, result)
            outputs = sorted(visit.glob("anat/*_FLAIR.nii.gz"))
            self.assertEqual(len(outputs), 2)
            self.assertTrue(all(df.digest(o) != df.digest(src) for o in outputs))
            self.assertEqual(len(list((visit / "anat").iterdir())), 3)
            (root / "stop").touch()
            self.assertNotEqual(prep("--overwrite").returncode, 0)
            self.assertTrue(all(o.is_file() for o in outputs))
            result = subprocess.run(
                ["bash", "code/deface_flair.sh", "--dry-run"],
                cwd=root,
                env=env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result)
            self.assertIn("'already defaced': 2", result.stdout)


if __name__ == "__main__":
    unittest.main()
