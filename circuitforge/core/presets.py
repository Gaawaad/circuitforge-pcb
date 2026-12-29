"""Starting points for the board limits.

Manufacturer presets repeat figures the manufacturer publishes, with the page
and the date they were read. They describe the least that the standard process
accepts, not good targets. A value the page does not give stays at the generic
value and is listed as such, never guessed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace

from .rules import Limits
from .units import mil, mm

READ_ON = "2026-12-29"


@dataclass(frozen=True)
class Preset:
    key: str
    name: str
    note: str
    published: Mapping[str, int] = field(default_factory=dict)
    source: str = ""

    @property
    def limits(self) -> Limits:
        return replace(Limits(), **self.published)

    @property
    def unpublished(self) -> list[str]:
        """Limits that the source does not state."""
        return [f.name for f in fields(Limits) if self.source and f.name not in self.published]


PRESETS: dict[str, Preset] = {
    p.key: p
    for p in (
        Preset(
            "generic",
            "Generic, cautious",
            "Moderate values chosen for CircuitForge that suit many two-layer processes. They are not from a "
            "manufacturer, so compare them with yours.",
        ),
        Preset(
            "jlcpcb-2",
            "JLCPCB, 2 layers, 1 oz",
            "The least pad ring is 0.18 mm, but 0.25 mm or more is recommended. V-cut edges need 0.4 mm to copper. "
            "Hole to hole is the figure for pads; vias alone may be 0.2 mm apart. The via ring follows from the "
            "smallest via, 0.25 mm with a 0.15 mm hole.",
            {
                "clearance": mm(0.1),
                "trace_width": mm(0.1),
                "via_diameter": mm(0.25),
                "via_drill": mm(0.15),
                "via_ring": mm(0.05),
                "pad_drill": mm(0.15),
                "pad_ring": mm(0.18),
                "hole_spacing": mm(0.45),
                "hole_clearance": mm(0.2),
                "edge_clearance": mm(0.2),
                "silk_clearance": mm(0.15),
            },
            "https://jlcpcb.com/capabilities/Capabilities",
        ),
        Preset(
            "oshpark-2",
            "OSH Park, 2 layers",
            "",
            {
                "clearance": mil(6),
                "trace_width": mil(6),
                "via_diameter": mil(20),
                "via_drill": mil(10),
                "via_ring": mil(5),
                "pad_drill": mil(10),
                "pad_ring": mil(5),
                "hole_spacing": mil(5),
                "edge_clearance": mil(15),
            },
            "https://docs.oshpark.com/services/two-layer/",
        ),
        Preset(
            "aisler-2",
            "AISLER, 2 layers, Simple",
            "The via diameter follows from the smallest drill and ring.",
            {
                "clearance": mm(0.15),
                "trace_width": mm(0.2),
                "via_drill": mm(0.3),
                "via_ring": mm(0.2),
                "via_diameter": mm(0.7),
                "pad_drill": mm(0.5),
                "pad_ring": mm(0.3),
                "hole_spacing": mm(0.3),
                "hole_clearance": mm(0.25),
                "edge_clearance": mm(0.3),
                "silk_clearance": mm(0.125),
            },
            "https://community.aisler.net/t/2-layer-simple-design-rules/3735",
        ),
    )
}
