"""Which objects on the board can be selected with the mouse and with Select all."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..core.model import Component, Cutout, Layer, Outline, SilkText, Trace, Via, Zone

#: Kinds of objects, then sides of the board: field of the filter -> label.
KINDS = {
    "components": "Components",
    "traces": "Traces",
    "vias": "Vias",
    "zones": "Zones",
    "texts": "Texts",
    "outline": "Edges",  # the board edge and cut-outs
}
SIDES = {"top": "Top", "inner": "Inner", "bottom": "Bottom"}


@dataclass(frozen=True)
class SelectionFilter:
    components: bool = True
    traces: bool = True
    vias: bool = True
    zones: bool = True
    texts: bool = True
    outline: bool = True
    top: bool = True
    inner: bool = True  # makes no difference on a board without inner layers
    bottom: bool = True
    layer: Layer | None = None  # only this one copper layer, whatever the sides say

    def allows(self, obj: object) -> bool:
        if isinstance(obj, Component):
            return self.components and self._side(obj.side)
        if isinstance(obj, Trace):
            return self.traces and self._side(obj.layer)
        if isinstance(obj, Zone):
            return self.zones and self._side(obj.layer)
        if isinstance(obj, SilkText):
            return self.texts and self._side(obj.side)
        if isinstance(obj, Via) and self.layer:
            return False  # a via belongs to all layers
        if isinstance(obj, Via):
            # A via is copper of both sides: working on one side must not take it from the other.
            # The inner layers do not count, because their switch is hidden on a board with two layers.
            return self.vias and self.top and self.bottom
        return self.outline if isinstance(obj, (Outline, Cutout)) else True

    @property
    def edges_only(self) -> bool:
        """Whether the board edges are the only kind that can be selected."""
        return self.outline and not (self.components or self.traces or self.vias or self.zones or self.texts)

    def _side(self, layer: Layer) -> bool:
        if self.layer:
            return layer is self.layer
        return self.inner if layer.number else self.top if layer is Layer.TOP else self.bottom

    def switched(self, name: str, on: bool) -> SelectionFilter:
        layer = None if name in SIDES else self.layer
        return replace(self, **{name: on}, layer=layer)

    def alone(self, name: str) -> SelectionFilter:
        """Only this kind or side, or all kinds or sides again when it is the only one already."""
        group = KINDS if name in KINDS else SIDES
        only = {key: key == name for key in group}
        if all(getattr(self, key) == on for key, on in only.items()) and not (group is SIDES and self.layer):
            only = dict.fromkeys(group, True)
        return replace(self, **only, layer=self.layer if group is KINDS else None)

    def on_layer(self, layer: Layer | None) -> SelectionFilter:
        return replace(self, **dict.fromkeys(SIDES, True), layer=layer)

    @property
    def name(self) -> str:
        """The preset that this is, or what it lets through."""
        for label, preset in PRESETS.items():
            if preset == self:
                return label
        if self.layer:
            return f"{replace(self, layer=None).name} on {self.layer.label.lower()}"
        kinds = [label for key, label in KINDS.items() if getattr(self, key)]
        sides = [label.lower() for key, label in SIDES.items() if getattr(self, key)]
        if not kinds or (not sides and kinds != ["Edges"]):
            return "Nothing" if not self.outline else "Edges"
        text = ", ".join(kinds)
        if len(sides) == len(SIDES):
            return text
        return f"{text} (only {sides[0]})" if len(sides) == 1 else f"{text} ({' and '.join(sides)})"


def _only(*kinds: str, side: str | None = None) -> SelectionFilter:
    return SelectionFilter(**{k: k in kinds for k in KINDS}, **{s: side in (None, s) for s in SIDES})


EVERYTHING = SelectionFilter()
#: Every kind switched off, so that one click on a kind chooses it alone.
NOTHING = _only()
#: Of use only on a board with inner layers.
INNER_ONLY = "Inner copper only"
PRESETS = {
    "Everything": EVERYTHING,
    "Components only": _only("components"),
    "Traces only": _only("traces"),
    "Vias only": _only("vias"),
    "Zones only": _only("zones"),
    "Texts only": _only("texts"),
    "Board edges only": _only("outline"),
    "Top copper only": _only("traces", "zones", side="top"),
    INNER_ONLY: _only("traces", "zones", side="inner"),
    "Bottom copper only": _only("traces", "zones", side="bottom"),
}
