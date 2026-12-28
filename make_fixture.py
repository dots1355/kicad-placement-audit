"""Create an inert placement-export fixture, not an electrical design."""

import argparse
from pathlib import Path
import pcbnew as p


def point(x, y):
    return p.VECTOR2I(p.FromMM(x), p.FromMM(y))


def add(board, ref, kind, x, y, rot, flags=0, bottom=False):
    fp = p.FOOTPRINT(board)
    fp.SetFPID(p.LIB_ID("AuditFixture", kind))
    fp.SetReference(ref)
    fp.SetValue("dummy_" + kind)
    fp.SetAttributes((p.FP_THROUGH_HOLE if kind == "through" else p.FP_SMD) | flags)
    fp.SetLayer(p.F_Cu)
    fp.SetPosition(point(x, y))
    for i, padkind in enumerate(["smd", "through"] if kind == "mixed" else [kind], 1):
        pad = p.PAD(fp)
        pad.SetNumber(str(i))
        pad.SetPosition(point(x + (i - 1) * 1.5, y))
        pad.SetSize(point(1, 1))
        if padkind == "through":
            pad.SetShape(p.PAD_SHAPE_CIRCLE)
            pad.SetAttribute(p.PAD_ATTRIB_PTH)
            pad.SetDrillSize(point(0.5, 0.5))
            pad.SetLayerSet(pad.PTHMask())
        else:
            pad.SetShape(p.PAD_SHAPE_RECT)
            pad.SetAttribute(p.PAD_ATTRIB_SMD)
            pad.SetLayerSet(pad.SMDMask())
        fp.Add(pad)
    if bottom:
        fp.Flip(point(x, y), p.FLIP_DIRECTION_LEFT_RIGHT)
    fp.SetOrientationDegrees(rot)
    board.Add(fp)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    if p.Version() != "10.0.8":
        raise RuntimeError("fixture generator is pinned to KiCad pcbnew 10.0.8")
    args.output_dir.mkdir(exist_ok=False)
    board = p.BOARD()
    board.GetDesignSettings().SetAuxOrigin(point(10, 20))
    add(board, "R1", "smd", 25, 30, 30)
    add(board, "R2", "smd", 35, 40, -45, bottom=True)
    add(board, "R3", "smd", 45, 35, 90, p.FP_DNP)
    add(board, "R4", "smd", 55, 35, 0, p.FP_EXCLUDE_FROM_POS_FILES)
    add(board, "R5", "smd", 65, 35, 180, p.FP_EXCLUDE_FROM_BOM)
    add(board, "J1", "through", 30, 50, 0)
    add(board, "U1", "mixed", 50, 50, 15)
    # rectangle outlines only; not routed, no circuit or netlist.
    outline = p.PCB_SHAPE(board)
    outline.SetShape(p.SHAPE_T_RECT)
    outline.SetStart(point(15, 25))
    outline.SetEnd(point(75, 60))
    outline.SetLayer(p.Edge_Cuts)
    outline.SetWidth(p.FromMM(0.1))
    board.Add(outline)
    path = args.output_dir / "dummy.kicad_pcb"
    if not p.SaveBoard(str(path), board):
        raise RuntimeError("fixture save failed")
    fp = {x.GetReference(): x for x in board.GetFootprints()}
    left, right = fp["R1"].GetPosition(), fp["R5"].GetPosition()
    fp["R1"].SetPosition(right)
    fp["R5"].SetPosition(left)
    swapped = args.output_dir / "swapped.kicad_pcb"
    if not p.SaveBoard(str(swapped), board):
        raise RuntimeError("swapped fixture save failed")
    print("fixtures", path, swapped)


if __name__ == "__main__":
    main()
