"""The results of a simulation in words, for the assistant."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from ..core.quantity import format_quantity
from ..core.simulation import Analysis
from .simulate import Curve, Results, measure


def rounded(value: float) -> float:
    """Leaves out what is only an error of the calculation."""
    return 0.0 if abs(value) < 2e-11 else value


def corners(curve: Curve) -> list[float]:
    """The frequencies where a response has fallen 3 dB below its highest value, below and above it."""
    values = curve.decibels()
    top = max(range(len(values)), key=values.__getitem__)
    edge = values[top] - 3.0103
    found = []
    for steps in (range(top, 0, -1), range(top, len(values) - 1)):
        way = -1 if steps.step < 0 else 1
        for k in steps:
            if values[k + way] <= edge < values[k]:
                share = (values[k] - edge) / (values[k] - values[k + way])
                found.append(curve.x[k] * (curve.x[k + way] / curve.x[k]) ** share)
                break
    return found


def describe(curve: Curve, analysis: Analysis) -> str:
    """The numbers of one curve."""
    if analysis is Analysis.AC:
        values = curve.decibels()
        picks = [0, len(values) // 4, len(values) // 2, 3 * len(values) // 4, -1]
        shown = ", ".join(f"{format_quantity(curve.x[k], 'Hz')}: {values[k]:.1f} dB" for k in picks)
        if found := corners(curve):
            shown += f", 3 dB below the highest at {' and '.join(format_quantity(f, 'Hz') for f in found)}"
        return shown
    if analysis is Analysis.OP:
        return format_quantity(rounded(curve.y[-1]), curve.unit, 4)
    m = measure(curve)
    shown = ", ".join(
        f"{n} {format_quantity(v, curve.unit)}" for n, v in (("low", m.low), ("high", m.high), ("mean", m.mean))
    )
    if analysis is Analysis.TRAN and m.frequency:
        shown += f", frequency {format_quantity(m.frequency, 'Hz')}"
    return shown


def report(results: Results, curves: Sequence[Curve], only: Collection[str] | None = None) -> str:
    """``only`` limits the tables to nets and parts with these names."""
    analysis = results.analysis
    lines = [f"Simulation with ngspice: {analysis.label}."]
    if analysis is Analysis.TRAN:
        lines[0] += f" {format_quantity(results.settings.duration, 's')} were calculated."
    lines += [f"{curve.label}: {describe(curve, analysis)}" for curve in curves]
    if analysis is not Analysis.AC:
        nets = [(n, v) for n, v in results.net_voltages() if only is None or n in only]
        volts = ", ".join(f"{n} {format_quantity(rounded(v), 'V')}" for n, v in nets[:40])
        lines.append(f"Voltages at the end: {volts}")
        parts = [p for p in results.part_points() if p.power and (only is None or p.ref in only)]
        hot = sorted(parts, key=lambda p: -abs(p.power or 0))[:15]
        lines.append("Power at the end: " + ", ".join(f"{p.ref} {format_quantity(p.power or 0, 'W')}" for p in hot))
    lines.append("Assumptions: " + "; ".join(dict.fromkeys(results.deck.notes)))
    return "\n".join(lines)
