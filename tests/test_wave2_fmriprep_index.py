from importlib.util import find_spec
import json
from pathlib import Path
import sys
import tempfile
import unittest

CODE = Path(__file__).resolve().parents[1] / "code"
sys.path.insert(0, str(CODE))


@unittest.skipUnless(find_spec("niworkflows") and find_spec("bids"), "needs fMRIPrep dependencies")
class Wave2IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "bids"
        self.db = Path(tmp.name) / "index"
        self.db.mkdir()
        self.root.mkdir()
        (self.root / "dataset_description.json").write_text('{"Name":"test","BIDSVersion":"1.9.0"}')
        self.filters = json.loads((CODE / "fmriprep_config.json").read_text())
        for sub in ("10001", "10002"):
            for ses in ("01", "02"):
                visit = self.root / f"sub-{sub}/ses-{ses}"
                for dirname in ("func", "fmap"):
                    (visit / dirname).mkdir(parents=True)
                prefix = f"sub-{sub}_ses-{ses}"
                if ses == "01":
                    (visit / "anat").mkdir()
                    (visit / f"anat/{prefix}_run-1_T1w.nii.gz").touch()
                for task in ("ugr", "doors", "socialdoors"):
                    stem = f"{prefix}_task-{task}_run-1"
                    for e in range(1, 5):
                        for part in ("mag", "phase"):
                            (visit / f"func/{stem}_echo-{e}_part-{part}_bold.nii.gz").touch()
                    (visit / f"func/{stem}_sbref.nii.gz").touch()
                    for kind in ("fieldmap", "magnitude"):
                        (visit / f"fmap/{prefix}_acq-{task}_run-1_{kind}.nii.gz").touch()

    def test_reopened_database_selects_only_reviewed_inputs(self):
        from index_wave2_fmriprep import build_index, BIDSLayout, collect_data
        build_index(self.root, "10001", self.db, self.filters)
        self.assertTrue((self.db / "layout_index.sqlite").is_file())
        db = BIDSLayout(str(self.root), database_path=self.db, reset_database=False)
        self.assertEqual(db.get(subject="10001", session="01", datatype="func"), [])
        self.assertEqual(db.get(subject="10001", session="01", datatype="fmap"), [])
        data, _ = collect_data(db, "10001", session_id=["01", "02"], bids_filters=self.filters)
        self.assertEqual(len(data["bold"]), 3)
        self.assertEqual(len(data["t1w"]), 1)
        with self.assertRaisesRegex(ValueError, "empty database"):
            build_index(self.root, "10001", self.db, self.filters)

    def test_incomplete_selection_stops_before_fmriprep(self):
        from index_wave2_fmriprep import build_index
        next(self.root.glob("sub-10001/ses-02/func/*_echo-4_part-mag_bold.nii.gz")).unlink()
        with self.assertRaisesRegex(ValueError, "four magnitude echoes"):
            build_index(self.root, "10001", self.db, self.filters)
