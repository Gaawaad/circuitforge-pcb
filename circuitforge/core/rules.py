"""Design rules of a board: limits, net classes, overrides and accepted violations.

Only values live here. The checks that use them are in :mod:`drc`.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from .units import mm

RULES_ID = "rules"
OFF = "Off"


@dataclass(frozen=True, slots=True)
class AcceptedIssue:
    """An accepted rule violation, with the reason it is accepted."""

    key: str
    text: str
    reason: str
    #: What was measured when it was accepted. Anything worse is reported again.
    measured: int | None = None


@dataclass(frozen=True, slots=True)
class Limits:
    """Smallest allowed values for the whole board, in nanometres."""

    clearance: int = mm(0.2)
    trace_width: int = mm(0.2)
    via_diameter: int = mm(0.6)
    via_drill: int = mm(0.3)
    via_ring: int = mm(0.15)
    pad_drill: int = mm(0.3)
    pad_ring: int = mm(0.2)
    hole_spacing: int = mm(0.3)
    hole_clearance: int = mm(0.25)
    edge_clearance: int = mm(0.3)
    silk_clearance: int = mm(0.1)


#: field of Limits -> label for people
LIMIT_LABELS: dict[str, str] = {
    "clearance": "Copper clearance",
    "trace_width": "Trace width",
    "via_diameter": "Via diameter",
    "via_drill": "Via drill",
    "via_ring": "Via annular ring",
    "pad_drill": "Pad drill",
    "pad_ring": "Pad annular ring",
    "hole_spacing": "Hole to hole",
    "hole_clearance": "Hole to copper",
    "edge_clearance": "Copper to board edge",
    "silk_clearance": "Silkscreen to pad",
}


@dataclass(frozen=True, slots=True)
class NetLimits:
    """Limits that a net class or a net may set for itself. None means inherited."""

    clearance: int | None = None
    trace_width: int | None = None
    via_diameter: int | None = None
    via_drill: int | None = None

    def over(self, base: NetLimits) -> NetLimits:
        """These limits, with gaps filled from ``base``."""
        return NetLimits(
            *(getattr(base, f.name) if (own := getattr(self, f.name)) is None else own for f in fields(self))
        )


#: Sets nothing, so everything comes from the class or the board.
INHERIT = NetLimits()
NET_LIMITS: tuple[str, ...] = tuple(f.name for f in fields(NetLimits))


@dataclass(frozen=True, slots=True)
class NetClass:
    id: str
    name: str
    limits: NetLimits = INHERIT


@dataclass(frozen=True, slots=True)
class LengthGroup:
    """Nets whose traces are to be equally long."""

    id: str
    name: str
    #: The length that all of them get; None is the length of the longest one.
    target: int | None = None
    #: How much a trace may differ from that.
    tolerance: int = mm(0.1)
    #: How far the waves that make a trace longer may reach to the side.
    height: int = mm(4)
    #: Free space between neighbouring lines of a wave; None is twice the width of the trace.
    gap: int | None = None


@dataclass(frozen=True, slots=True)
class DesignRules:
    limits: Limits = Limits()
    #: Key of the preset the limits were taken from; they may have been edited since.
    preset: str = "generic"
    classes: tuple[NetClass, ...] = ()
    #: (rule, "Error" | "Warning" | "Info" | "Off") where changed from the default.
    severities: tuple[tuple[str, str], ...] = ()
    accepted: tuple[AcceptedIssue, ...] = ()
    id: str = RULES_ID
    length_groups: tuple[LengthGroup, ...] = ()

    def length_group(self, key: str | None) -> LengthGroup | None:
        return next((g for g in self.length_groups if g.id == key), None)

    def net_class(self, key: str | None) -> NetClass | None:
        return next((c for c in self.classes if c.id == key), None)

    def board_limits(self) -> NetLimits:
        return NetLimits(*(getattr(self.limits, name) for name in NET_LIMITS))

    def inherited(self, net_class: str | None) -> NetLimits:
        """What applies to a net of this class that sets nothing itself."""
        found = self.net_class(net_class)
        return found.limits.over(self.board_limits()) if found else self.board_limits()
