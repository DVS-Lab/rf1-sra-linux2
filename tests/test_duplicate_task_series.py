"""Inventory audit must find displaced matches without changing eligibility."""
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
import audit_duplicate_task_series as audit
import check_wave2_stage as wave2


def episode(first=23, label="SocialDoors_face", volumes=872, norm=False):
    protocol = f"task-{label}_TR1615"
    rows = []
    for offset, suffix, count in [(0, "_SBRef", 4), (1, "_SBRef_Pha", 4),
                                   (2, "", volumes), (3, "_Pha", volumes)]:
        description = protocol + suffix
        rows.append(SimpleNamespace(series_id=f"{first + offset}-{description}",
            protocol_name=protocol, series_description=description, dim3=51, dim4=count,
            image_type=("ORIGINAL", "NORM") if norm and offset == 2 else ("ORIGINAL",)))
    return rows


def selected(rows):
    return audit.normalize(audit.heuristics_XA30.infotodict(rows))


def save(root, rows, subject="11935", session="01", mapping=None):
    folder = root / f"bids/.heudiconv/{subject}/ses-{session}/info"
    folder.mkdir(parents=True)
    table = folder / f"dicominfo_ses-{session}.tsv"
    with table.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(vars(rows[0])), delimiter="\t")
        writer.writeheader()
        writer.writerows(vars(r) for r in rows)
    if mapping is None:
        mapping = audit.heuristics_XA30.infotodict(rows)
    (folder / "conversion.auto.txt").write_text(repr(mapping))
    (root / f"bids/sub-{subject}/ses-{session}").mkdir(parents=True)
    return table


class Wave2StageTests(unittest.TestCase):
    def staged(self, ugr_runs, duplicate=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        rows = episode() + episode(27, "SocialDoors_doors")
        runs = ["socialdoors_run-1", "doors_run-1"]
        for i in range(ugr_runs):
            rows.extend(episode(31 + 4 * i, "UGR", 960))
            runs.append(f"ugr_run-{i+1}")
        if duplicate:
            rows.extend(episode(40))
        save(root, rows, "10001", "02")
        func = root / "bids/sub-10001/ses-02/func"
        func.mkdir()
        for run in runs:
            for echo in range(1, 5):
                for part in ("mag", "phase"):
                    for ext in ("nii.gz", "json"):
                        name = f"sub-10001_ses-02_task-{run}_echo-{echo}_part-{part}_bold.{ext}"
                        (func / name).write_bytes(b"{}")
        return root

    def test_expected_one_or_two_ugr(self):
        for n in (1, 2):
            with self.subTest(n=n), redirect_stdout(io.StringIO()):
                root = self.staged(n)
                wave2.check_stage(root, "10001", n)
                with self.assertRaisesRegex(ValueError, "BOLD mismatch"):
                    wave2.check_images(root, "10001", 3 - n)

    def test_missing_echo_and_empty_sidecar(self):
        root = self.staged(2)
        next(root.rglob("*phase_bold.json")).write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "empty"):
            wave2.check_images(root, "10001", 2)
        next(root.rglob("*phase_bold.nii.gz")).unlink()
        with self.assertRaisesRegex(ValueError, "BOLD mismatch"):
            wave2.check_images(root, "10001", 2)

    def test_overwritten_faces_match_is_held(self):
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "task-series"):
            wave2.check_stage(self.staged(2, duplicate=True), "10001", 2)

    def test_truncated_ugr_not_hidden_by_one_good_run(self):
        root = self.staged(1)
        table = next(root.rglob("dicominfo_ses-02.tsv"))
        with table.open("a", newline="") as f:
            writer = csv.writer(f, delimiter="\t")
            for row in episode(40, "UGR", 240):
                writer.writerow(vars(row).values())
        with self.assertRaisesRegex(ValueError, "nonstandard UGR.*42@.*dim4=240.*43@.*dim4=240"):
            wave2.check_stage(root, "10001", 1)


class DuplicateSeriesTests(unittest.TestCase):
    def legacy(self, first=23, label="SocialDoors_face", volumes=872):
        rows = episode(first, label, volumes, norm=True)
        # Legacy phase images did not carry the newer _Pha description suffix.
        rows[3].series_description = rows[2].series_description
        rows[3].image_type = ("ORIGINAL", "P")
        return rows

    def test_explicit_roles_clear_wrong_view_but_keep_raw_evidence(self):
        rows = self.legacy()
        mappings = {"saved": audit.normalize(audit.heuristics_rf1.infotodict(rows))}
        raw = audit.inspect(rows, mappings)
        pending, resolved = audit.reconcile_roles(rows, mappings, raw)
        self.assertTrue(raw)
        self.assertEqual(pending, [])
        self.assertEqual(len(resolved), len(raw))
        self.assertTrue(all(r["verified_phase"].startswith("26@") for r in resolved))

    def test_real_legacy_repeat_is_not_hidden(self):
        rows = self.legacy() + self.legacy(27)
        mappings = {"saved": audit.normalize(audit.heuristics_rf1.infotodict(rows))}
        raw = audit.inspect(rows, mappings)
        pending, _ = audit.reconcile_roles(rows, mappings, raw)
        self.assertTrue(any(r["view"] == "current_RF1" for r in pending))
        self.assertTrue(any(r["finding"] == "candidate_omitted_from_saved_mapping" for r in pending))

    def test_11935_and_reviewed_repeat_remain_visible(self):
        rows = episode() + episode(27)
        mappings = {"saved": selected(rows)}
        raw = audit.inspect(rows, mappings)
        pending, resolved = audit.reconcile_roles(rows, mappings, raw)
        self.assertEqual(pending, raw)
        self.assertEqual(resolved, [])

    def test_unknown_conflicting_or_missing_phase_evidence_does_not_clear(self):
        for mode in ["unknown", "conflict", "missing_saved_phase", "wrong_saved_mag"]:
            rows = self.legacy()
            mappings = {"saved": audit.normalize(audit.heuristics_rf1.infotodict(rows))}
            if mode == "unknown":
                rows[3].image_type = ("ORIGINAL",)
            elif mode == "conflict":
                rows[3].image_type = ("NORM", "P")
            elif mode == "missing_saved_phase":
                mappings["saved"][("socialdoors", "phase")] = []
            else:
                mappings["saved"][("socialdoors", "mag")] = [rows[3].series_id]
            raw = audit.inspect(rows, mappings)
            pending, resolved = audit.reconcile_roles(rows, mappings, raw)
            self.assertEqual(pending, raw, mode)
            self.assertEqual(resolved, [], mode)

    def test_conflicting_auto_edit_does_not_clear_current_rule_warning(self):
        rows = self.legacy()
        good = audit.normalize(audit.heuristics_rf1.infotodict(rows))
        bad = dict(good)
        bad[("socialdoors", "phase")] = []
        mappings = {"auto": good, "edit": bad}
        pending, resolved = audit.reconcile_roles(rows, mappings, audit.inspect(rows, mappings))
        self.assertTrue(any(r["view"] == "current_XA30" for r in pending))
        self.assertTrue(any(r["view"] == "auto_vs_XA30" for r in resolved))
        self.assertFalse(any(r["view"] == "edit_vs_XA30" for r in resolved))

    def test_role_report_partition_and_integrity(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            root = Path(tmp)
            rows = self.legacy()
            save(root, rows, mapping=audit.heuristics_rf1.infotodict(rows))
            out = root / "reports"
            self.assertEqual(audit.build(root, out), 0)
            self.assertEqual(audit.check(root, out), 0)
            summary = json.loads((out / "summary.json").read_text())
            self.assertEqual(summary["finding_rows"], 0)
            self.assertGreater(summary["resolved_view_artifact_rows"], 0)
            self.assertEqual(summary["raw_finding_rows"], summary["resolved_view_artifact_rows"])
            self.assertIn("phase", (out / "series_roles.tsv").read_text())
            (out / "resolved_view_artifacts.tsv").write_text("changed")
            with self.assertRaisesRegex(ValueError, "output changed"):
                audit.check(root, out)

    def test_normal_single_run_and_two_ugr_runs_are_not_duplicates(self):
        for rows in [episode(), episode(label="UGR", volumes=960) +
                     episode(27, label="UGR", volumes=960)]:
            self.assertEqual(audit.inspect(rows, {"saved": selected(rows)}), [])

    def test_11935_like_overwrite_omission_and_extra_sbref(self):
        rows = episode() + episode(27)
        mapping = selected(rows)
        mapping[("socialdoors", "sbref")] = [rows[0].series_id, rows[4].series_id]
        findings = audit.inspect(rows, {"saved": mapping})
        types = {r["finding"] for r in findings}
        self.assertEqual(types, {"current_rule_overwrites_match",
            "candidate_omitted_from_saved_mapping", "saved_bold_sbref_count_mismatch"})
        displaced = next(r for r in findings if r["view"] == "current_XA30" and r["part"] == "mag")
        self.assertTrue(displaced["omitted"].startswith("25@"))
        self.assertTrue(displaced["selected"].startswith("29@"))

    def test_both_complete_runs_retained_still_exposes_current_rule_risk(self):
        rows = episode() + episode(27)
        mapping = selected(rows)
        for part, indices in [("mag", [2, 6]), ("phase", [3, 7]), ("sbref", [0, 4])]:
            mapping[("socialdoors", part)] = [rows[i].series_id for i in indices]
        findings = audit.inspect(rows, {"saved": mapping})
        self.assertEqual({r["finding"] for r in findings}, {"current_rule_overwrites_match"})

    def test_omission_detected_even_when_task_key_absent(self):
        findings = audit.inspect(episode() + episode(27), {"saved": {}})
        self.assertIn("candidate_omitted_from_saved_mapping", {r["finding"] for r in findings})

    def test_old_rf1_rules_are_checked_too(self):
        rows = episode(norm=True) + episode(27, norm=True)
        findings = audit.inspect(rows, {})
        self.assertTrue(any(r["view"] == "current_RF1" and r["part"] == "mag" for r in findings))

    def test_partial_series_not_misrepresented_as_full_match(self):
        rows = episode(volumes=680)
        self.assertEqual(audit.inspect(rows, {"saved": selected(rows)}), [])

    def test_repeated_cross_task_unknown_and_mismatched_mapping(self):
        rows = episode()
        mapping = selected(rows)
        mapping[("doors", "mag")] = [rows[2].series_id] * 2
        mapping[("doors", "phase")] = ["99-not-in-inventory"]
        types = {r["finding"] for r in audit.inspect(rows, {"saved": mapping})}
        self.assertTrue({"same_series_assigned_repeatedly", "same_bold_series_multiple_tasks",
            "mapped_series_not_in_inventory", "saved_mag_phase_count_mismatch"} <= types)

    def test_reference_preserves_distinct_identity_but_hides_header_labels(self):
        self.assertNotEqual(audit.ref("25-PRIVATE_A"), audit.ref("25-PRIVATE_B"))
        self.assertNotIn("PRIVATE", audit.ref("25-PRIVATE_A"))

    def test_build_check_all_sessions_without_roster_or_policy_edits(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            root = Path(tmp)
            save(root, episode())
            save(root, episode(), subject="11207", session="02")
            policy = root / "settled-exclusions.tsv"
            policy.write_text("11207\texcluded\n")
            before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
            out = root / "reports"
            self.assertEqual(audit.build(root, out), 0)
            self.assertEqual(audit.check(root, out), 0)
            self.assertEqual(json.loads((out / "summary.json").read_text())["audited_sessions"], 2)
            for p, data in before.items():
                self.assertEqual(p.read_bytes(), data)
            with self.assertRaisesRegex(ValueError, "new output"):
                audit.build(root, out)

    def test_changed_source_or_output_invalidates_check(self):
        for target in ["source", "output", "new_inventory"]:
            with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
                root = Path(tmp)
                table = save(root, episode())
                out = root / "reports"
                audit.build(root, out)
                if target == "source":
                    table.write_text(table.read_text() + "\n")
                elif target == "output":
                    (out / "findings.tsv").write_text("changed")
                else:
                    save(root, episode(), session="02")
                with self.assertRaises(ValueError):
                    audit.check(root, out)

    def test_missing_inventory_is_not_a_clean_cohort(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            root = Path(tmp)
            save(root, episode())
            (root / "bids/sub-99999/ses-01").mkdir(parents=True)
            out = root / "reports"
            self.assertEqual(audit.build(root, out), 1)
            with self.assertRaisesRegex(ValueError, "incomplete"):
                audit.check(root, out)

    def test_malformed_mapping_is_not_executed_or_silently_skipped(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            root = Path(tmp)
            table = save(root, episode())
            marker = root / "executed"
            (table.parent / "conversion.auto.txt").write_text(
                f"__import__('pathlib').Path({str(marker)!r}).touch()")
            self.assertEqual(audit.build(root, root / "reports"), 1)
            self.assertFalse(marker.exists())

    def test_duplicate_inventory_id_and_missing_mapping_fail_closed(self):
        for mode in ["duplicate_id", "no_mapping"]:
            with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
                root = Path(tmp)
                rows = episode()
                if mode == "duplicate_id":
                    rows[1].series_id = rows[0].series_id
                table = save(root, rows)
                if mode == "no_mapping":
                    (table.parent / "conversion.auto.txt").unlink()
                self.assertEqual(audit.build(root, root / "reports"), 1)


if __name__ == "__main__":
    unittest.main()
