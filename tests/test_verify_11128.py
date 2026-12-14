import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import verify_11128 as check


class Verify11128(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "SMITH-SRA-11128-2/SMITH-SRA-11128-2"
        self.times = []
        self.series = {}
        for i, desc in enumerate(("SocialDoors_doors", "SocialDoors_face", "UGR", "UGR")):
            (self.source / "scans" / str(i)).mkdir(parents=True)
            self.series[str(i)] = SimpleNamespace(
                SeriesDescription=desc, SeriesNumber=3 + i * 4, SeriesDate="20010101",
                SeriesTime=f"12{i}003", PatientID="SMITH-SRA-11128-2", StudyInstanceUID="1.2.3")
            self.times.append(f"2001-01-01T12:{i}0:00")

    def verify(self, stage=None):
        def files(path, pattern):
            return [path / "test.dcm"] * (872 if path.name in ("0", "1") else 960)

        def read(path, **kwargs):
            return self.series[path.parent.name]

        original = Path.glob
        with patch.object(check, "triggers", return_value=self.times), patch.object(
            Path, "glob", lambda p, g: files(p, g) if g.endswith(".dcm") else original(p, g)
        ):
            check.verify(self.root, self.root, read, stage)

    def test_series_and_references(self):
        func = self.root / "bids/sub-11128/ses-02/func"
        func.mkdir(parents=True)
        for i, task in enumerate(("doors_run-1", "socialdoors_run-1", "ugr_run-1", "ugr_run-2")):
            prefix = f"sub-11128_ses-02_task-{task}"
            number = self.series[str(i)].SeriesNumber
            ref = func / f"{prefix}_sbref.json"
            ref.write_text(json.dumps({"SeriesNumber": number - 2}))
            for echo in range(1, 5):
                for part, offset in (("mag", 0), ("phase", 1)):
                    path = func / f"{prefix}_echo-{echo}_part-{part}_bold.json"
                    path.write_text(json.dumps({"SeriesNumber": number + offset}))
        self.verify(self.root)
        ref.write_text('{"SeriesNumber": 1}')
        with self.assertRaisesRegex(check.RepairError, "reference series"):
            self.verify(self.root)

    def test_timing_mismatch(self):
        self.times[-1] = "2001-01-01T12:31:00"
        with self.assertRaisesRegex(check.RepairError, "four-run match"):
            self.verify()

    def test_conflicting_registration(self):
        self.series["0"].PatientID = "Smith-SRA-11128-1"
        with self.assertRaisesRegex(check.RepairError, "registration"):
            self.verify()

    def test_conflicting_studies(self):
        self.series["1"].StudyInstanceUID = "1.2.4"
        with self.assertRaisesRegex(check.RepairError, "study"):
            self.verify()

    def test_ambiguous_alias(self):
        with patch.object(Path, "iterdir", return_value=iter([
                self.source.parent, self.root / "Smith-SRA-11128-2"])):
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                check.primary_source_dir(self.root, "11128", "02")
