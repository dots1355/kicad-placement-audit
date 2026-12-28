"""Reproduce 32 explicit placement-export policies over one inert board."""

import csv
import hashlib
import itertools
import json
from pathlib import Path
import subprocess
import tempfile
from collections import Counter

from placement_audit import isolated_environment

ROOT = Path(__file__).resolve().parent
board = ROOT / "fixture/dummy.kicad_pcb"
options = ("exclude-dnp", "smd-only", "exclude-fp-th", "use-drill-file-origin", "bottom-negate-x")
# Independently specified fixture roster from make_fixture.py, not from exports.
reference = {
    "R1": (25, 30, 30, "top", True, False, False),
    "R2": (35, 40, -45, "bottom", True, False, False),
    "R3": (45, 35, 90, "top", True, False, True),
    "R5": (65, 35, 180, "top", True, False, False),
    "J1": (30, 50, 0, "top", False, True, False),
    "U1": (50, 50, 15, "top", True, True, False),
}


# R4 is excluded from position by board attribute. R5 excluded from BOM only.
def expected(flags):
    dnp, smd, th, origin, negate = flags
    result = {}
    for ref, (x, y, rot, side, is_smd, has_th, is_dnp) in reference.items():
        if (dnp and is_dnp) or (smd and not is_smd) or (th and has_th):
            continue
        x -= 10 if origin else 0
        y -= 20 if origin else 0
        if negate and side == "bottom":
            x = -x
        result[ref] = (float(x), float(-y), float(rot), side)
    return result


if not __debug__:
    raise RuntimeError("Run the census without disabling assertions")
assert (
    hashlib.sha256(board.read_bytes()).hexdigest()
    == "0490becce872ff3bd62e3ebb9fb32dd4e7daeb33d746efbf6b4ce004be8b66ff"
)
with tempfile.TemporaryDirectory(prefix="placement-census-") as tmp:
    out = Path(tmp)
    environment = isolated_environment(out)
    snapshot = out / "board.kicad_pcb"
    snapshot.write_bytes(board.read_bytes())
    version_proc = subprocess.run(
        ["kicad-cli", "version"],
        env=environment,
        cwd=out,
        check=True,
        capture_output=True,
        timeout=20,
    )
    assert not version_proc.stderr.strip(), "unexpected KiCad version diagnostics"
    version = version_proc.stdout.decode("ascii").strip()
    assert version == "10.0.8"
    rows = []
    for flags in itertools.product((False, True), repeat=5):
        label = "".join(str(int(x)) for x in flags)
        path = out / (label + ".csv")
        command = [
            "kicad-cli",
            "pcb",
            "export",
            "pos",
            "--format",
            "csv",
            "--side",
            "both",
            "--units",
            "mm",
        ]
        command += ["--" + opt for opt, on in zip(options, flags) if on]
        command += ["-o", str(path), str(snapshot)]
        proc = subprocess.run(
            command, env=environment, cwd=out, check=True, capture_output=True, timeout=20
        )
        assert not proc.stderr.strip(), (label, "unexpected export diagnostics")
        with path.open(newline="") as source:
            data = list(csv.DictReader(source))
        got = {
            x["Ref"]: (float(x["PosX"]), float(x["PosY"]), float(x["Rot"]), x["Side"]) for x in data
        }
        assert len(data) == len(got)
        assert got == expected(flags), (label, got, expected(flags))
        rows.append(
            {
                "profile": label,
                "rows": len(data),
                "references": sorted(got),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
counts = Counter(x["rows"] for x in rows)
refsets = Counter(tuple(x["references"]) for x in rows)
hashes = Counter(x["sha256"] for x in rows)
pair_counts = Counter()
for a, b in itertools.combinations(rows, 2):
    pair_counts["all_pairs"] += 1
    if a["rows"] == b["rows"]:
        pair_counts["equal_row_count"] += 1
        if a["references"] != b["references"]:
            pair_counts["equal_count_different_refs"] += 1
    if a["references"] == b["references"] and a["sha256"] != b["sha256"]:
        pair_counts["equal_refs_different_payload"] += 1
    if a["sha256"] == b["sha256"]:
        pair_counts["identical_bytes"] += 1
receipt = {
    "kicad_version": version,
    "board_sha256": hashlib.sha256(board.read_bytes()).hexdigest(),
    "options": list(options),
    "profiles": rows,
    "unique_row_counts": len(counts),
    "unique_reference_sets": len(refsets),
    "unique_csv_payloads": len(hashes),
    "pairs": dict(pair_counts),
}
assert receipt == json.loads(
    ROOT.joinpath("policy-census.json").read_text()
), "census receipt differs"
print(json.dumps({k: v for k, v in receipt.items() if k != "profiles"}, indent=2, sort_keys=True))
