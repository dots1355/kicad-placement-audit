"""Offline KiCad placement CSV audit against a declared standalone-board export."""

import argparse
from collections import Counter
import csv
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

VERSION = "10.0.8"
OPTIONS = ("exclude_dnp", "smd_only", "exclude_fp_th", "use_drill_file_origin", "bottom_negate_x")
FIELDS = ("Ref", "Val", "Package", "PosX", "PosY", "Rot", "Side")
DECIMAL = re.compile(r"[+-]?(?:[0-9]{1,12}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})\Z")
PROFILE_FIELDS = (
    "schema",
    "kicad_version",
    "board_sha256",
    "standalone_default_variant",
    "side",
    "units",
    "position_tolerance_mm",
    "rotation_tolerance_deg",
    *OPTIONS,
)


class Indeterminate(Exception):
    def __init__(self, message, receipt=None):
        super().__init__(message)
        self.receipt = receipt


def sha(data):
    return hashlib.sha256(data).hexdigest()


def hash_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def unique_keys(pairs):
    out = {}
    for key, val in pairs:
        if key in out:
            raise Indeterminate(f"duplicate JSON key: {key}")
        out[key] = val
    return out


def number(text, field):
    if not isinstance(text, str) or not DECIMAL.fullmatch(text):
        raise Indeterminate(f"{field}: expected bounded decimal string")
    return Decimal(text)


def load_profile(data, board_hash):
    try:
        p = json.loads(data.decode("utf-8"), object_pairs_hook=unique_keys)
    except (UnicodeError, ValueError, RecursionError) as e:
        raise Indeterminate("invalid profile JSON") from e
    if not isinstance(p, dict) or set(p) != set(PROFILE_FIELDS):
        raise Indeterminate("profile fields must match documented schema")
    if p["schema"] != "placement-audit.profile.v1":
        raise Indeterminate("unsupported profile schema")
    if p["kicad_version"] != VERSION:
        raise Indeterminate(f"this version supports KiCad {VERSION} only")
    if p["board_sha256"] != board_hash:
        raise Indeterminate("board SHA-256 does not match declared profile")
    if p["standalone_default_variant"] is not True:
        raise Indeterminate("only standalone default-variant export is supported")
    if p["side"] not in ("front", "back", "both") or p["units"] not in ("mm", "in"):
        raise Indeterminate("invalid side or units")
    if any(type(p[o]) is not bool for o in OPTIONS):
        raise Indeterminate("all option flags must be explicitly boolean")
    pos = number(p["position_tolerance_mm"], "position tolerance")
    rot = number(p["rotation_tolerance_deg"], "rotation tolerance")
    if pos < 0 or not 0 <= rot < 180:
        raise Indeterminate("invalid tolerance")
    return p


def parse_csv(data, label):
    """Strict KiCad CSV schema; return raw string/numeric evidence by exact Ref."""
    try:
        source = io.StringIO(data.decode("utf-8-sig"), newline="")
        reader = csv.reader(source, strict=True)
        header = next(reader, None)
        if header is None or len(header) != len(FIELDS) or set(header) != set(FIELDS):
            raise Indeterminate(f"{label}: unexpected columns")
        out = {}
        for row in reader:
            if len(row) != len(FIELDS):
                raise Indeterminate(f"{label}:{reader.line_num}: wrong number of fields")
            r = dict(zip(header, row))
            ref = r["Ref"]
            if not ref or ref != ref.strip():
                raise Indeterminate(f"{label}:{reader.line_num}: invalid reference")
            if ref in out:
                raise Indeterminate(f"{label}:{reader.line_num}: duplicate reference {ref!r}")
            if r["Side"] not in ("top", "bottom"):
                raise Indeterminate(f"{label}:{reader.line_num}: invalid side")
            for k in ("PosX", "PosY", "Rot"):
                r[k] = number(r[k], f"{label}:{reader.line_num}:{k}")
            out[ref] = r
        return out
    except (UnicodeError, csv.Error) as e:
        raise Indeterminate(f"{label}: malformed CSV") from e


def angle_distance(a, b):
    distance = abs(a - b) % Decimal(360)
    return min(distance, Decimal(360) - distance)


def compare(expected, observed, profile):
    # Coordinates only; no transformations inferred from rows or a fitted offset.
    scale = Decimal("25.4") if profile["units"] == "in" else Decimal(1)
    pt = number(profile["position_tolerance_mm"], "position tolerance")
    rt = number(profile["rotation_tolerance_deg"], "rotation tolerance")
    missing = sorted(expected.keys() - observed.keys())
    extra = sorted(observed.keys() - expected.keys())
    mismatches = {}
    counts = Counter()
    maximum = Decimal(0)
    maximum_angle = Decimal(0)
    shared = expected.keys() & observed.keys()
    for ref in sorted(shared):
        a, b = expected[ref], observed[ref]
        diff = {}
        for k in ("Val", "Package", "Side"):
            if a[k] != b[k]:
                diff[k] = {"expected": a[k], "observed": b[k]}
        for k in ("PosX", "PosY"):
            delta = abs(a[k] - b[k]) * scale
            maximum = max(maximum, delta)
            if delta > pt:
                diff[k] = {
                    "expected": str(a[k]),
                    "observed": str(b[k]),
                    "absolute_delta_mm": str(delta),
                }
        delta = angle_distance(a["Rot"], b["Rot"])
        maximum_angle = max(maximum_angle, delta)
        if delta > rt:
            diff["Rot"] = {
                "expected": str(a["Rot"]),
                "observed": str(b["Rot"]),
                "modulo_delta_deg": str(delta),
            }
        if diff:
            mismatches[ref] = diff
            counts.update(diff.keys())
    if missing or extra or mismatches:
        status = "MISMATCH_UNDER_DECLARED_EXPORT_POLICY"
    elif not expected:
        status = "INDETERMINATE_EMPTY_ROSTER"
    else:
        status = "MATCH_UNDER_DECLARED_EXPORT_POLICY"
    return {
        "status": status,
        "expected_references": len(expected),
        "observed_references": len(observed),
        "common_references": len(shared),
        "missing_references": missing,
        "off_roster_references": extra,
        "mismatches": mismatches,
        "mismatch_field_counts": dict(sorted(counts.items())),
        "max_common_coordinate_delta_mm": str(maximum) if shared else None,
        "max_common_rotation_delta_deg": str(maximum_angle) if shared else None,
    }


def isolated_environment(root):
    # Avoid using active user settings or project sidecars. This is not an OS sandbox.
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
    for key, name in (
        ("HOME", "home"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_RUNTIME_DIR", "runtime"),
    ):
        p = root / name
        p.mkdir(mode=0o700)
        env[key] = str(p)
    private_tmp = root / "tmp"
    private_tmp.mkdir(mode=0o700)
    env.update(TMPDIR=str(private_tmp), TMP=str(private_tmp), TEMP=str(private_tmp))
    return env


def replay(board_data, profile, cli, timeout):
    with TemporaryDirectory(prefix="placement-audit-") as tmp:
        root = Path(tmp)
        env = isolated_environment(root)
        board = root / "snapshot.kicad_pcb"
        board.write_bytes(board_data)
        output = root / "expected.csv"
        binary_hash = hash_file(cli)
        proc = subprocess.run(
            [str(cli), "version"], capture_output=True, env=env, cwd=root, timeout=timeout
        )
        if (
            proc.returncode != 0
            or proc.stderr.strip()
            or proc.stdout.strip() != profile["kicad_version"].encode("ascii")
        ):
            raise Indeterminate(
                "KiCad version differs from declared exact version",
                {
                    "binary_sha256": binary_hash,
                    "arguments": ["version"],
                    "returncode": proc.returncode,
                    "stdout_sha256": sha(proc.stdout),
                    "stderr_sha256": sha(proc.stderr),
                },
            )
        flags = ["--" + o.replace("_", "-") for o in OPTIONS if profile[o]]
        args = [
            "pcb",
            "export",
            "pos",
            "--format",
            "csv",
            "--side",
            profile["side"],
            "--units",
            profile["units"],
            *flags,
        ]
        command = [str(cli), *args, "--output", output.name, board.name]
        proc = subprocess.run(command, capture_output=True, env=env, cwd=root, timeout=timeout)
        receipt = {
            "version": profile["kicad_version"],
            "binary_sha256": binary_hash,
            "arguments": args,
            "stdout_sha256": sha(proc.stdout),
            "stderr_sha256": sha(proc.stderr),
            "returncode": proc.returncode,
        }
        if proc.returncode != 0 or not output.is_file():
            raise Indeterminate(f"KiCad export unsuccessful (exit {proc.returncode})", receipt)
        if proc.stderr.strip():
            raise Indeterminate(
                "KiCad export produced diagnostics on stderr; review separately", receipt
            )
        if hash_file(cli) != binary_hash:
            raise Indeterminate("KiCad CLI executable changed during replay", receipt)
        return output.read_bytes(), receipt


def audit(board_path, observed_path, profile_path, cli, timeout=60):
    report = {
        "schema": "placement-audit.report.v1",
        "scope": "same-version standalone default-variant KiCad CSV export, not original run provenance",
        "limitations": [
            "No BOM, schematic, electrical, assembly or manufacturing validation.",
            "No coordinate registration, variant inference or package-geometry equivalence.",
            "Profile and board hash bind a declared replay, not historical source or authorship.",
            "Standalone snapshot and fresh config do not constitute an OS security sandbox.",
        ],
    }
    try:
        data = {}
        for name, path in (
            ("board", board_path),
            ("observed", observed_path),
            ("profile", profile_path),
        ):
            data[name] = path.read_bytes()
            report[name] = {"sha256": sha(data[name]), "bytes": len(data[name])}
        p = load_profile(data["profile"], report["board"]["sha256"])
        report["declared_policy"] = p
        observed = parse_csv(data["observed"], "observed")
        ican = shutil.which(str(cli))
        if ican is None:
            raise Indeterminate("KiCad CLI executable unavailable")
        export, receipt = replay(data["board"], p, Path(ican).resolve(), timeout)
        report["replay"] = receipt
        report["expected_csv"] = {"sha256": sha(export), "bytes": len(export)}
        expected = parse_csv(export, "replayed expected")
        report.update(compare(expected, observed, p))
    except Indeterminate as e:
        report.update(status="INDETERMINATE", reason=str(e))
        if e.receipt is not None:
            report["failed_replay"] = e.receipt
    except (OSError, subprocess.TimeoutExpired) as e:
        report.update(status="INDETERMINATE", reason=str(e))
    return report


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("board", type=Path)
    a.add_argument("positions", type=Path)
    a.add_argument("profile", type=Path)
    a.add_argument("--kicad-cli", default="kicad-cli")
    a.add_argument("--timeout-seconds", type=int, default=60)
    args = a.parse_args(argv)
    if args.timeout_seconds <= 0:
        a.error("timeout must be positive")
    r = audit(args.board, args.positions, args.profile, args.kicad_cli, args.timeout_seconds)
    print(json.dumps(r, sort_keys=True, indent=2, ensure_ascii=True))
    return {
        "MATCH_UNDER_DECLARED_EXPORT_POLICY": 0,
        "MISMATCH_UNDER_DECLARED_EXPORT_POLICY": 1,
    }.get(r["status"], 2)


if __name__ == "__main__":
    raise SystemExit(main())
