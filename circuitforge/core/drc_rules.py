"""The design rules: what each one means, why it matters and what to do."""

from __future__ import annotations

from .checks import Priority, Rule, Severity

E, W, INFO = Severity.ERROR, Severity.WARNING, Severity.INFO
CRITICAL, LOW = Priority.CRITICAL, Priority.LOW

RULES = {
    r.id: r
    for r in (
        Rule(
            "clearance",
            "Copper of different nets too close",
            E,
            "Etching can leave copper between them, which shorts the nets. Move or reroute one of them, or use a "
            "narrower trace at this place.",
        ),
        Rule(
            "short",
            "Short circuit",
            E,
            "Copper of different nets touches, so the nets are joined on the finished board. Reroute one of them, or "
            "put both on the same net if that is what you want.",
            priority=CRITICAL,
        ),
        Rule(
            "unrouted",
            "Connection is not routed",
            E,
            "Both ends belong to the same net but no copper joins them. Route a trace between them.",
            priority=CRITICAL,
        ),
        Rule(
            "pad-without-net",
            "Copper reaches a pad without a net",
            W,
            "The pad is joined to other copper, but the design does not say that it should be. Assign the net, or "
            "remove the copper.",
        ),
        Rule(
            "pad-open",
            "Pad is not on any net",
            INFO,
            "Nothing will be connected to it. That is fine for pins the datasheet allows to stay open.",
        ),
        Rule(
            "single-pad-net", "Net has only one pad", INFO, "A net with one pad connects nothing. It may be unfinished."
        ),
        Rule(
            "trace-end",
            "Trace ends in the open",
            W,
            "A loose end does nothing useful and can act as an antenna. Finish the trace or delete it.",
        ),
        Rule(
            "length-mismatch",
            "Traces of a group are not equally long",
            W,
            "Signals that belong together arrive at different times. Match the lengths in the Lengths panel, which adds "
            "waves to the shorter traces, or allow a larger difference for the group.",
        ),
        Rule(
            "pair-skew",
            "One trace of a pair is longer",
            W,
            "Both halves of a differential signal have to arrive together, or part of it turns into noise. Use Match "
            "in the Pairs panel, which adds small waves to the shorter trace, or allow a larger difference.",
        ),
        Rule(
            "pair-apart",
            "Traces of a pair are not side by side",
            W,
            "Away from each other, the traces pick up noise and have another impedance. Draw them together with "
            "Route pair, or allow a longer way apart for this pair.",
        ),
        Rule(
            "pair-impedance",
            "Pair does not have its impedance",
            W,
            "A wrong impedance reflects part of the signal. It depends on the width of the traces, the gap between "
            "them and the copper plane below. Put a ground zone on the next layer, without interruptions along the "
            "pair, and use the width that the pair's settings work out for this layer.",
        ),
        Rule(
            "trace-width",
            "Trace is too narrow",
            E,
            "Thin copper may be etched away, or be too weak for the current this net carries. Make it wider.",
        ),
        Rule(
            "via-diameter",
            "Via is too small",
            E,
            "The manufacturer may not be able to make it reliably. Use a larger via.",
        ),
        Rule(
            "drill",
            "Hole is too small",
            E,
            "Very small holes break drills and are hard to plate, or cost extra. Use a larger hole.",
        ),
        Rule(
            "annular-ring",
            "Copper ring around a hole is too thin",
            E,
            "Drills wander a little. With a thin ring the hole can break out of the copper and the connection fails. "
            "Use a larger pad or a smaller hole.",
        ),
        Rule(
            "hole-spacing",
            "Holes are too close together",
            E,
            "The thin wall between them can break while drilling. Move them apart.",
        ),
        Rule(
            "hole-clearance",
            "Copper too close to a hole",
            E,
            "The drill can cut into the copper, and a screw or plating can short it. Move the copper away.",
        ),
        Rule(
            "edge-clearance",
            "Copper too close to the board edge",
            E,
            "Cutting the board out can expose or tear this copper. Move it inwards.",
        ),
        Rule(
            "outside-board",
            "Object crosses the board edge",
            E,
            "Anything beyond the outline or over a cut-out is cut off. Move it, or change the edge.",
            priority=CRITICAL,
        ),
        Rule(
            "body-overlap",
            "Parts occupy the same space",
            E,
            "The bodies of two parts run into each other, so they cannot both be mounted. Move one of them. Sizes come "
            "from the 3D model, or from a typical body of the package.",
            priority=CRITICAL,
        ),
        Rule(
            "body-pins",
            "Leads come out under a part on the other side",
            W,
            "The leads of a through-hole part stick out where another part sits on the other side. Move one of them, "
            "or solder and trim the leads before the other part is mounted.",
        ),
        Rule(
            "body-edge",
            "Part reaches past the board edge",
            INFO,
            "This is normal for connectors and buttons. Check that the enclosure and the panel leave room for it.",
        ),
        Rule(
            "body-height",
            "Part is taller than allowed",
            E,
            "The part does not fit under the height limit of its side of the board.",
        ),
        Rule(
            "zone-net",
            "Copper zone without a net",
            W,
            "Copper that is connected to nothing can pick up noise. Choose the net it belongs to, usually ground.",
        ),
        Rule(
            "zone-empty",
            "Copper zone has no copper",
            W,
            "Nothing of it is left after clearances and isolated parts are taken away. Check its net, its place and "
            "its settings.",
        ),
        Rule(
            "zone-island",
            "Isolated part of a copper zone",
            W,
            "This copper reaches nothing on its net. Join it with a via, or let the zone remove isolated parts.",
        ),
        Rule(
            "zone-spokes",
            "Pad is joined to its zone by a single spoke",
            W,
            "One spoke may be too thin for the current and break easily. Make room around the pad, or use wider "
            "spokes or a solid connection.",
        ),
        Rule(
            "outline-missing",
            "No board outline",
            W,
            "The manufacturer cannot know the shape of the board. Draw it with the outline tool.",
        ),
        Rule(
            "outline-invalid",
            "Board outline is not usable",
            E,
            "It must be a single closed shape whose sides do not cross.",
            priority=CRITICAL,
        ),
        Rule(
            "cutout-invalid",
            "Cut-out is not usable",
            E,
            "A cut-out is a closed shape inside the board that touches neither the board edge nor another cut-out. "
            "Move it, change its shape, or delete it.",
            priority=CRITICAL,
        ),
        Rule(
            "courtyard-overlap",
            "Parts overlap",
            E,
            "The parts need the same space and may not fit when the board is assembled. Move them apart.",
        ),
        Rule(
            "duplicate-reference",
            "Several parts have the same reference",
            E,
            "Assembly lists would mix them up. Give each part its own reference.",
        ),
        Rule(
            "silk-over-pad",
            "Silkscreen too close to a pad or hole",
            W,
            "Ink on a pad disturbs soldering, so manufacturers cut it away. Move the parts apart, or the text away, if the marking matters.",
            priority=LOW,
        ),
        Rule(
            "silk-overlap",
            "Silkscreens overlap",
            W,
            "The markings will be hard to read. Move the parts or the text apart.",
            priority=LOW,
        ),
        Rule(
            "silk-edge",
            "Silkscreen crosses the board edge",
            INFO,
            "What is beyond the edge will be missing. That is normal for connectors that overhang.",
        ),
    )
}
