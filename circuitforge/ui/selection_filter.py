"""Which objects on the board can be selected with the mouse and with Select all."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..core.model import Component, Layer, Outline, Trace, Via, Zone

#: Kinds of objects, then sides of the board: field of the filter -> label.
KINDS = {
    "components": "Components",
    "traces": "Traces",
    "vias": "Vias",
    "zones": "Zones",
    "outline": "Outline",
}
SIDES = {"top": "Top", "bottom": "Bottom"}


@dataclass(frozen=True)
class SelectionFilter:
    components: bool = True
    traces: bool = True
    vias: bool = True
    zones: bool = True
    outline: bool = True
    top: bool = True
    bottom: bool = True

    def allows(self, obj: object) -> bool:
        if isinstance(obj, Component):
            return self.components and self._side(obj.side)
        if isinstance(obj, Trace):
            return self.traces and self._side(obj.layer)
        if isinstance(obj, Zone):
            return self.zones and self._side(obj.layer)
        if isinstance(obj, Via):
            # A via is copper of both sides: working on one side must not take it from the other.
            return self.vias and self.top and self.bottom
        return self.outline if isinstance(obj, Outline) else True

    def _side(self, layer: Layer) -> bool:
        return self.top if layer is Layer.TOP else self.bottom

    def switched(self, name: str, on: bool) -> SelectionFilter:
        return replace(self, **{name: on})

    @property
    def name(self) -> str:
        """The preset that this is, or what it lets through."""
        for label, preset in PRESETS.items():
            if preset == self:
                return label
        kinds = [label for key, label in KINDS.items() if getattr(self, key)]
        sides = [label for key, label in SIDES.items() if getattr(self, key)]
        if not kinds or (not sides and kinds != ["Outline"]):
            return "Nothing" if not self.outline else "Outline"
        text = ", ".join(kinds)
        return text if len(sides) != 1 else f"{text} ({sides[0].lower()} side)"


def _only(*kinds: str, side: str | None = None) -> SelectionFilter:
    return SelectionFilter(**{k: k in kinds for k in KINDS}, **{s: side in (None, s) for s in SIDES})


EVERYTHING = SelectionFilter()
PRESETS = {
    "Everything": EVERYTHING,
    "Components only": _only("components"),
    "Traces only": _only("traces"),
    "Vias only": _only("vias"),
    "Zones only": _only("zones"),
    "Top copper only": _only("traces", "zones", side="top"),
    "Bottom copper only": _only("traces", "zones", side="bottom"),
}
