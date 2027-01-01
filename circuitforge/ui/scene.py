"""Finds the objects of a board that are near a place, without looking at all of them.

The scene follows the board: after an edit only the objects that changed are
looked at again. Large boards stay quick to draw and to click on that way.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..core.geometry import BBox, bbox_overlap, bbox_union
from ..core.model import Board, BoardObject, Component, SilkText, Trace, Via

CELL = 4_000_000
#: Objects that touch more squares than this are looked at every time.
MOST_CELLS = 100


class Scene:
    def __init__(self) -> None:
        self._board: Board | None = None
        self._revision = -1
        self._known: dict[str, BoardObject] = {}
        self._boxes: dict[str, BBox] = {}
        self._where: dict[str, list[tuple[int, int]]] = {}
        self._cells: dict[tuple[int, int], set[str]] = {}
        self._large: set[str] = set()
        self._order: dict[str, int] = {}
        #: Net names by id.
        self.names: dict[str, str] = {}

    def follow(self, board: Board) -> None:
        """Bring the scene up to date with a board."""
        if board is self._board and board.revision == self._revision:
            return
        if board is not self._board:
            self.__init__()  # type: ignore[misc]
        self._board, self._revision = board, board.revision
        known, objects = self._known, board.objects
        for key in [k for k in known if k not in objects]:
            self._remove(key)
        for key, obj in objects.items():
            if known.get(key) is not obj:
                self._remove(key)
                self._add(board, key, obj)
        self._order = {key: i for i, key in enumerate(objects)}
        self.names = {n.id: n.name for n in board.nets}

    def _remove(self, key: str) -> None:
        self._known.pop(key, None)
        self._boxes.pop(key, None)
        self._large.discard(key)
        for cell in self._where.pop(key, ()):
            self._cells[cell].discard(key)

    def _add(self, board: Board, key: str, obj: BoardObject) -> None:
        self._known[key] = obj
        box = board.object_bbox(obj)
        if box is None:
            return
        self._boxes[key] = box
        cells = _cells(box)
        if cells is None or not isinstance(obj, (Component, SilkText, Trace, Via)):
            self._large.add(key)
            return
        self._where[key] = cells
        for cell in cells:
            self._cells.setdefault(cell, set()).add(key)

    def near(self, box: BBox) -> list[BoardObject]:
        """Objects whose extent overlaps ``box``, in the order of the board."""
        x0, y0, x1, y1 = box
        i0, i1, j0, j1 = x0 // CELL, x1 // CELL, y0 // CELL, y1 // CELL
        keys: Iterable[str]
        if (i1 - i0 + 1) * (j1 - j0 + 1) > len(self._cells):
            keys = self._boxes
        else:
            some = set(self._large)
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    some.update(self._cells.get((i, j), ()))
            keys = some
        boxes, known = self._boxes, self._known
        found = [k for k in keys if bbox_overlap(boxes[k], box)]
        found.sort(key=self._order.__getitem__)
        return [known[k] for k in found]

    def box(self, ids: Iterable[str]) -> BBox | None:
        return bbox_union(self._boxes[k] for k in ids if k in self._boxes)


def _cells(box: BBox) -> list[tuple[int, int]] | None:
    """The squares a box touches, or None when there are too many."""
    i0, i1, j0, j1 = box[0] // CELL, box[2] // CELL, box[1] // CELL, box[3] // CELL
    if (i1 - i0 + 1) * (j1 - j0 + 1) > MOST_CELLS:
        return None
    return [(i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)]
