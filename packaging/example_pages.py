"""Puts the drawing of a large example on several sheets, for ``make_examples.py``."""

from __future__ import annotations

from dataclasses import replace

from circuitforge.core.model import new_id
from circuitforge.core.netlist import build_netlist
from circuitforge.core.schematic import FIRST, GRID, PAGES_ID, SETTINGS, Schematic, Sheet, SheetList, Wire
from circuitforge.core.sheet_edits import same_connections
from circuitforge.core.sheet_ops import SheetChanges, _pieces, place_for

#: The name of every sheet with its parts, in rows from the top to the bottom.
Pages = dict[str, tuple[str, ...]]
APART = 10 * GRID


def blocks(sch: Schematic) -> dict[str, set[str]]:
    """For every part the ids of all that is drawn together with it, with the parts that wires lead to."""
    group = {part.ref: {part.id} for part in sch.parts}
    refs = {part.id: part.ref for part in sch.parts}
    for piece in _pieces(sch).nets:
        owners = piece.owners()
        joined = owners.union(*(group[refs[k]] for k in owners if k in refs))
        for key in joined & refs.keys():
            group[refs[key]] = joined
    return group


def on_pages(sch: Schematic, pages: Pages) -> SheetChanges:
    """The same circuit, with every block in its row on its sheet."""
    group, done = blocks(sch), set[str]()
    sheets: list[Sheet] = []
    changes: SheetChanges = {}
    for name, rows in pages.items():
        sheet = Sheet(new_id("sht") if sheets else FIRST, name)
        sheets.append(sheet)
        y = 0
        placed: SheetChanges = {}
        for row in rows:
            x = low = 0
            for ref in row.split():
                ids = group[ref] - done
                if not ids:  # drawn together with a part before it
                    continue
                done |= ids
                box = sch.bbox(ids)
                assert box
                low = min(low, box[1] - box[3])
                placed |= _shifted(sch, ids, x - box[0], y - box[3], sheet.id)
                x += box[2] - box[0] + APART
            y += low - APART
        box = Schematic({k: o for k, o in placed.items() if o}).bbox()
        assert box
        changes |= _shifted(Schematic({k: o for k, o in placed.items() if o}), set(placed), *place_for(box, None))
    left = {k for k in sch.objects if k not in SETTINGS} - done
    if left:
        names = sorted(p.ref for p in sch.parts if p.id in left)
        raise ValueError(f"These parts have no sheet: {', '.join(names) or left}")
    changes[PAGES_ID] = SheetList(tuple(sheets))
    same_connections(sch, changes)
    return changes


def _shifted(sch: Schematic, ids: set[str], dx: int, dy: int, sheet: str | None = None) -> SheetChanges:
    dx, dy = round(dx / GRID) * GRID, round(dy / GRID) * GRID
    found: SheetChanges = {}
    for key in ids:
        obj = sch.objects[key]
        if isinstance(obj, Wire):
            (ax, ay), (bx, by) = obj.start, obj.end
            new = replace(obj, start=(ax + dx, ay + dy), end=(bx + dx, by + dy))
        else:
            x, y = obj.position
            new = replace(obj, position=(x + dx, y + dy))
        found[key] = replace(new, sheet=sheet) if sheet else new
    return found


def draw_again(sch: Schematic, pages: Pages) -> None:
    """Lay out the sheets of an example that is made already. Its board stays as it is."""
    before = build_netlist(sch).partition()
    sch.apply(on_pages(sch, pages))
    assert build_netlist(sch).partition() == before
