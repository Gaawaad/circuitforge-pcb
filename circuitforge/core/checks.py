"""Board status messages for the Messages panel.

This covers connectivity and outline problems only. Clearances, annular
rings, spacing and the other manufacturing rules belong to the version 1.2
DRC engine and are not checked here.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum

from .connectivity import Connectivity
from .geometry import Point, bbox_contains, bbox_of, edges, point_in_polygon, polygon_problem, segments_intersect
from .model import Board, Component, Outline, Trace, Via


class Severity(StrEnum):
    ERROR = "Error"
    WARNING = "Warning"
    INFO = "Info"


@dataclass(frozen=True, slots=True)
class Issue:
    severity: Severity
    code: str
    text: str
    objects: tuple[str, ...] = ()
    location: Point | None = None
    key: str = ""  # identifies the violation in documented exceptions


def board_issues(board: Board, conn: Connectivity) -> list[Issue]:
    issues: list[Issue] = []
    outline = board.outline
    if outline is None:
        issues.append(Issue(Severity.WARNING, "outline-missing", "The board has no outline yet"))
    elif problem := polygon_problem(outline.points):
        issues.append(
            Issue(
                Severity.ERROR,
                "outline-invalid",
                f"The board outline is not usable: {problem}",
                (outline.id,),
                outline.points[0],
            )
        )
    else:
        issues += _outside(board, outline)

    for short in conn.shorts:
        names = " and ".join(board.net_name(n) for n in short.nets)
        where = f" at {', '.join(short.labels[:4])}" if short.labels else ""
        issues.append(
            Issue(Severity.ERROR, "short", f"Short circuit between {names}{where}", short.owners, short.location)
        )
    for loose in conn.unassigned:
        pads = ", ".join(loose.labels[:6]) + (" …" if len(loose.labels) > 6 else "")
        if loose.nets:
            text = f"Copper on {board.net_name(loose.nets[0])} reaches a pad that has no net ({pads})"
        else:
            text = f"Pads {pads} are joined by copper but have no net"
        issues.append(Issue(Severity.WARNING, "pad-without-net", text, loose.owners, loose.location))

    refs: dict[str, list[Component]] = defaultdict(list)
    for comp in board.components:
        refs[comp.ref.casefold()].append(comp)
    for group in refs.values():
        if len(group) > 1:
            issues.append(
                Issue(
                    Severity.ERROR,
                    "duplicate-reference",
                    f"{len(group)} components are called {group[0].ref}",
                    tuple(c.id for c in group),
                    group[1].position,
                )
            )

    for rat in conn.rats:
        ends = " to ".join(_end_name(board, owner, at) for owner, at in ((rat.a_owner, rat.a), (rat.b_owner, rat.b)))
        issues.append(
            Issue(
                Severity.WARNING,
                "unrouted",
                f"{board.net_name(rat.net)}: not routed from {ends}",
                (rat.a_owner, rat.b_owner),
                rat.a,
            )
        )
    for net in board.nets:
        if conn.nets[net.id].pads == 1:
            issues.append(
                Issue(Severity.INFO, "single-pad-net", f"{net.name} has only one pad, {board.pad_labels_on(net.id)[0]}")
            )
    return issues


def _end_name(board: Board, owner: str, at: Point) -> str:
    obj = board.objects.get(owner)
    if isinstance(obj, Component):
        return next((p.label for p in board.pads(obj) if p.center == at), obj.ref)
    return "a via" if isinstance(obj, Via) else "a trace end"


def _outside(board: Board, outline: Outline) -> list[Issue]:
    issues = []
    box = bbox_of(outline.points)
    sides = list(edges(outline.points))

    def crosses(a: Point, b: Point) -> bool:
        return any(segments_intersect(a, b, c, d) for c, d in sides)

    for obj in board.objects.values():
        if isinstance(obj, Component):
            pads = board.pads(obj)
            inside = all(
                bbox_contains(box, p.shape.bbox)
                and point_in_polygon(p.center, outline.points)
                and not any(crosses(a, b) for a, b in edges(p.shape.points))
                for p in pads
            )
            name, at = obj.ref, obj.position
        elif isinstance(obj, Trace):
            inside = point_in_polygon(obj.start, outline.points) and not crosses(obj.start, obj.end)
            name, at = "A trace", obj.start
        elif isinstance(obj, Via):
            inside, name, at = point_in_polygon(obj.position, outline.points), "A via", obj.position
        else:
            continue
        if not inside:
            issues.append(
                Issue(
                    Severity.ERROR, "outside-board", f"{name} is not completely inside the board outline", (obj.id,), at
                )
            )
    return issues
