import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
import shutil
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from subprocess import CompletedProcess

from placement_audit import audit, compare, parse_csv, replay, sha, VERSION

ROOT = Path(__file__).resolve().parent
BOARD = ROOT / "fixture/dummy.kicad_pcb"
PROFILE = ROOT / "fixture/profile.json"
POSITIONS = ROOT / "fixture/positions.csv"


def export_rows(data):
    return list(csv.DictReader(io.StringIO(data.decode(), newline="")))


def csv_bytes(rows):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(
        out, fieldnames=("Ref", "Val", "Package", "PosX", "PosY", "Rot", "Side")
    )
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.profile = json.loads(PROFILE.read_text())

    def run_case(self, positions, **changes):
        p = {**self.profile, **changes}
        profile_path = self.root / "profile.json"
        profile_path.write_text(json.dumps(p))
        observed = self.root / "observed.csv"
        observed.write_bytes(positions)
        return audit(BOARD, observed, profile_path, "kicad-cli")

    def test_actual_match_and_reordering(self):
        data = POSITIONS.read_bytes()
        r = self.run_case(data)
        self.assertEqual(r["status"], "MATCH_UNDER_DECLARED_EXPORT_POLICY")
        self.assertEqual(r["expected_references"], 3)
        self.assertEqual(r["expected_csv"]["sha256"], sha(data))
        rows = export_rows(data)
        rows[0]["Rot"] = str(Decimal(rows[0]["Rot"]) + 360)
        r = self.run_case(csv_bytes(list(reversed(rows))))
        self.assertEqual(r["status"], "MATCH_UNDER_DECLARED_EXPORT_POLICY")
        self.assertEqual(Decimal(r["max_common_rotation_delta_deg"]), Decimal(0))

    def test_origin_and_bottom_negation(self):
        for change in ({"use_drill_file_origin": False}, {"bottom_negate_x": False}):
            with self.subTest(change=change):
                r = self.run_case(POSITIONS.read_bytes(), **change)
                self.assertEqual(r["status"], "MISMATCH_UNDER_DECLARED_EXPORT_POLICY")
                self.assertFalse(r["missing_references"] or r["off_roster_references"])
                self.assertTrue(r["mismatches"])

    def test_same_count_stale_board_and_policy(self):
        r = audit(
            ROOT / "fixture/swapped.kicad_pcb",
            POSITIONS,
            ROOT / "fixture/swapped-profile.json",
            "kicad-cli",
        )
        self.assertEqual(r["status"], "MISMATCH_UNDER_DECLARED_EXPORT_POLICY")
        self.assertEqual(r["expected_references"], r["observed_references"])
        self.assertEqual(set(r["mismatches"]), {"R1", "R5"})
        self.assertEqual(r["mismatches"]["R1"]["PosX"]["absolute_delta_mm"], "40.000000")
        # Independently exported profiles equal in count, unequal in reference set.
        # One excludes DNP, the other excludes non-SMD footprints.
        p = {
            **self.profile,
            "exclude_dnp": False,
            "smd_only": True,
            "exclude_fp_th": False,
            "use_drill_file_origin": False,
            "bottom_negate_x": False,
        }
        observed, _ = replay(
            BOARD.read_bytes(),
            p,
            Path(shutil.which("kicad-cli") or "missing-kicad-cli").resolve(),
            60,
        )
        r = self.run_case(
            observed,
            exclude_dnp=True,
            smd_only=False,
            exclude_fp_th=False,
            use_drill_file_origin=False,
            bottom_negate_x=False,
        )
        self.assertEqual(r["expected_references"], r["observed_references"])
        self.assertEqual(r["missing_references"], ["J1"])
        self.assertEqual(r["off_roster_references"], ["R3"])

    def test_invalid_duplicate_missing_and_off_roster(self):
        rows = export_rows(POSITIONS.read_bytes())
        for data in (
            csv_bytes(rows + [rows[0]]),
            b"Ref,Val,Package,PosX,PosY,Rot,Side\nX,X,X,NaN,1,1,top\n",
            b"Ref,Ref,Rot\nX,Y,0\n",
        ):
            with self.subTest(data=data):
                r = self.run_case(data)
                self.assertEqual(r["status"], "INDETERMINATE")
        stale = rows[1:] + [{**rows[0], "Ref": "X999"}]
        r = self.run_case(csv_bytes(stale))
        self.assertEqual(r["status"], "MISMATCH_UNDER_DECLARED_EXPORT_POLICY")
        self.assertEqual(r["expected_references"], r["observed_references"])
        self.assertEqual(r["off_roster_references"], ["X999"])
        self.assertEqual(r["missing_references"], [rows[0]["Ref"]])

    def test_exact_version_and_hash(self):
        for changes in (
            {"kicad_version": "9.0.2"},
            {"board_sha256": "0" * 64},
            {"standalone_default_variant": False},
            {"exclude_dnp": 1},
        ):
            r = self.run_case(POSITIONS.read_bytes(), **changes)
            self.assertEqual(r["status"], "INDETERMINATE")
            self.assertNotIn("replay", r)
        r = audit(BOARD, POSITIONS, PROFILE, "missing-kicad-cli")
        self.assertEqual(r["status"], "INDETERMINATE")

    def test_units_and_numeric_boundaries(self):
        p = {**self.profile, "units": "in"}
        data, _ = replay(
            BOARD.read_bytes(),
            p,
            Path(shutil.which("kicad-cli") or "missing-kicad-cli").resolve(),
            60,
        )
        self.assertEqual(
            self.run_case(data, units="in")["status"], "MATCH_UNDER_DECLARED_EXPORT_POLICY"
        )
        expected = parse_csv(data, "expected")
        observed = {k: {**v} for k, v in expected.items()}
        ref = next(iter(observed))
        observed[ref]["PosX"] += Decimal("0.00001")
        observed[ref]["Rot"] -= Decimal("359.9")
        p = {**p, "position_tolerance_mm": "0.000254", "rotation_tolerance_deg": "0.1"}
        r = compare(expected, observed, p)
        self.assertEqual(r["status"], "MATCH_UNDER_DECLARED_EXPORT_POLICY")
        p["position_tolerance_mm"] = "0.000253"
        self.assertEqual(
            compare(expected, observed, p)["status"], "MISMATCH_UNDER_DECLARED_EXPORT_POLICY"
        )

    def test_cli_exit_codes_and_json(self):
        import subprocess
        import sys

        for board, profile, expected in (
            (BOARD, PROFILE, 0),
            (ROOT / "fixture/swapped.kicad_pcb", ROOT / "fixture/swapped-profile.json", 1),
            (ROOT / "fixture/swapped.kicad_pcb", PROFILE, 2),
        ):
            p = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "placement_audit.py"),
                    str(board),
                    str(POSITIONS),
                    str(profile),
                ],
                text=True,
                capture_output=True,
                timeout=90,
            )
            self.assertEqual(p.returncode, expected, p.stderr)
            self.assertIn("status", json.loads(p.stdout))

    def test_diagnostics_are_not_success(self):
        def mocked_run(command, **kwargs):
            if command[-1] == "version":
                return CompletedProcess(command, 0, b"10.0.8\n", b"")
            # Even an output identical to the known positive control must not pass
            # when the process produced warnings or failed.
            (Path(kwargs["cwd"]) / "expected.csv").write_bytes(POSITIONS.read_bytes())
            return CompletedProcess(command, 0, b"exported\n", b"warning\n")

        with patch("placement_audit.subprocess.run", side_effect=mocked_run):
            r = self.run_case(POSITIONS.read_bytes())
        self.assertEqual(r["status"], "INDETERMINATE")
        self.assertEqual(r["failed_replay"]["stderr_sha256"], sha(b"warning\n"))
        self.assertEqual(r["failed_replay"]["returncode"], 0)
        with patch(
            "placement_audit.subprocess.run",
            return_value=CompletedProcess([], 7, b"", b"version error"),
        ):
            r = self.run_case(POSITIONS.read_bytes())
        self.assertEqual(r["status"], "INDETERMINATE")
        self.assertEqual(r["failed_replay"]["arguments"], ["version"])
        self.assertEqual(r["failed_replay"]["returncode"], 7)

    def test_concurrent_replays(self):
        def actual(_):
            return audit(BOARD, POSITIONS, PROFILE, "kicad-cli")

        with ThreadPoolExecutor(max_workers=4) as workers:
            reports = list(workers.map(actual, range(12)))
        self.assertTrue(
            all(r["status"] == "MATCH_UNDER_DECLARED_EXPORT_POLICY" for r in reports), reports
        )

    def test_empty_or_missing_evidence(self):
        self.assertEqual(compare({}, {}, self.profile)["status"], "INDETERMINATE_EMPTY_ROSTER")
        r = self.run_case(b"Ref,Val,Package,PosX,PosY,Rot,Side\n")
        self.assertEqual(r["status"], "MISMATCH_UNDER_DECLARED_EXPORT_POLICY")
        self.assertEqual(r["observed_references"], 0)


if __name__ == "__main__":
    unittest.main()
