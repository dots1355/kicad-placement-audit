# KiCad placement audit

An offline placement-CSV consistency screen for an independently declared
KiCad 10.0.8 export policy. It replays the native position exporter from
a frozen standalone board snapshot, then compares exact reference identities,
top/bottom side, value, package, coordinates and circular rotation distances.
A matching count is not a matching placement file.

Project initiated by **gagezhang**. MIT for original source and synthetic
fixtures. KiCad is installed separately; this project does not redistribute
KiCad binaries, code, libraries or third-party board files. KiCad itself is
[GPL-licensed](https://www.kicad.org/about/licenses/); this independent
project is not affiliated with or endorsed by KiCad.

## Run

Tested on Linux x86-64, Python 3.12.16 and `kicad-cli version` = **10.0.8**.
The tool requires the exact version, not just a major version. Python
dependencies: standard library only. Install KiCad independently using a
trusted distribution. From this directory:

```sh
python -m unittest -v test_placement_audit.py
python placement_audit.py fixture/dummy.kicad_pcb fixture/positions.csv fixture/profile.json
python policy_census.py
```

The synthetic positive control exits 0. The following control uses the
old placement CSV against a different, hash-bound revision of the same inert
board; it exits 1 even though the reference set and row count are unchanged.

```sh
python placement_audit.py fixture/swapped.kicad_pcb fixture/positions.csv fixture/swapped-profile.json
```

Both original board files and their declared profiles are included. The
optional `make_fixture.py NEW_DIRECTORY` uses KiCad's own `pcbnew` 10.0.8
Python extension (on Debian it may require the system Python). It generates
an inert fixture, not a routed circuit. Regenerated board UUID and saved project
metadata may differ; do not replace the fixed fixture's hash with a regenerated
one. For a regenerated board, create a new profile and export anew.

## Why this matters: actual KiCad controls

The intentionally inert test board has seven footprint references. R4 is
explicitly excluded from position files; R5 is excluded from BOM only,
R3 is DNP; J1 is through-hole and U1 is a mixed-pad footprint marked SMD.
There is a bottom-side footprint R2, with an auxiliary origin at (10,20)
mm. The fixture contains no routed tracks or electrical circuit.

We actually executed all 32 combinations of five binary CLI flags
(`exclude-dnp`, `smd-only`, `exclude-fp-th`, `use-drill-file-origin`,
`bottom-negate-x`) for both sides and mm output on the same pinned board.
The independent fixture oracle checks the returned reference sets and
positions under every combination. In this snapshot:

| Statistic | Count |
|---|---:|
| Export profiles | 32 |
| Distinct row counts | 4 |
| Distinct reference sets | 6 |
| Distinct exact CSV payloads | 24 |
| Unordered profile pairs | 496 |
| Equal row count but different reference sets | 48 |
| Equal reference sets but different CSV payload | 72 |
| Identical CSV payload despite different profiles | 8 |

The last row is important: a placement table alone cannot always identify
the export options used. For example, the through-hole exclusion can make
the SMD-only flag redundant on this fixture. Excluding DNP and selecting
SMD-only each returns five references under the other default flags, but
they exclude different references (R3 versus J1). SMD-only retains the
mixed-pad U1; excluding through-hole pads removes it. BOM-only exclusion
does not remove R5 from this tested version's position export. These are
observations for the synthetic fixture, not claims about every KiCad version,
board variant or manufacturer.

In a second control, switching the R1 and R5 footprint positions keeps
the same three expected references and the same unordered pair of positions.
The old CSV nevertheless differs on both identities by 40 mm in X and
5 mm in Y. The audit detects the stale positions instead of treating
equal counts or an unordered point set as proof of matching artifacts.

The actual 32-profile receipt is [policy-census.json](policy-census.json).
The census script regenerates all exports in a temporary directory, checks
each against an independent reference oracle and verifies the aggregate
receipt, including all exact CSV hashes. It does not write over original
files. These controls neither establish buyer acceptance nor measure a
supplier's error rate.

## Declare the export profile

Use the exact fields in `fixture/profile.json`. Every boolean option must
be specified, not inferred. `board_sha256` must match the supplied native
board bytes. `kicad_version` must be 10.0.8 in this release.
`standalone_default_variant` must explicitly be true: no project sidecars,
project-dependent variables or named variants are loaded. The declared
`side` is front, back or both; `units` is mm or in. Same-version builds
and all options are significant. The executable SHA-256 and generated CSV
SHA-256 are included for comparison; the executable hash is not a complete
runtime identity or proof of the historical run.

The CSV is KiCad's standard 7-column export (Ref,Val,Package,PosX,PosY,Rot,Side).
Order may differ; each reference must be unique, and values/package/side are
exact strings. Numeric input is plain bounded decimal text, not scientific
notation. Coordinates are compared **axis-wise**, using exact decimal
arithmetic and 25.4 mm per inch when declared. The tolerance values must
be decimal strings; the angle distance is modulo 360 degrees and the angle
tolerance must be nonnegative and below 180°. This permits e.g. −45° and 315°
in the same coordinate convention. It does not infer mirrors, origins,
rotations, units, footprint substitutions or which components are populated.
Tolerances in the example are illustrative, not commercial acceptance
standards. Do not infer a profile from whichever options give the best match.

## Result and limits

- Exit 0: `MATCH_UNDER_DECLARED_EXPORT_POLICY`. Every expected reference
  is present once and agrees under the declared criteria.
- Exit 1: `MISMATCH_UNDER_DECLARED_EXPORT_POLICY`. Report missing/extra
  references and per-reference field discrepancies.
- Exit 2: `INDETERMINATE` or `INDETERMINATE_EMPTY_ROSTER`. Invalid or
  duplicate reference data, absent files, incompatible version/hash,
  export failure, timeout or stderr diagnostics are not successful
  validation. Completed failed CLI invocations retain their argument list,
  return code and stdout/stderr hashes when available. An empty expected and empty observed roster is not proof of
  a useful placement export.

The snapshot and temporary configuration/lock directory isolate the CLI
from the active user's settings and project sidecars; this is not an OS
security sandbox. Only use on authorized, trusted input or in an
appropriately resource- and network-isolated environment. No original
board or delivered CSV is changed. The temporary path is not a replacement
for original run evidence. A mismatch means mismatch under the **declared**
profile only; without the historical profile, do not label it a historical
execution error. Source bytes' SHA-256 proves identity to the checked file,
not when or by whom it was created. A generated reference CSV need not
match the bytes of reordered but semantically identical observed rows.

No BOM, schematic, netlist, board-rule, electrical, component sourcing,
variant-assembly or manufacturing validation is performed. A BOM may
legitimately include or omit references differently; its acceptance
requires a separate declared policy and native evidence. A correct position
export does not prove full trace replay or board electrical correctness.

Primary documentation: [KiCad 10 CLI reference](https://docs.kicad.org/10.0/en/cli/cli.html)
and [PCB editor documentation](https://docs.kicad.org/10.0/en/pcbnew/pcbnew.html).
