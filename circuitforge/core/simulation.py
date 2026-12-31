"""What a project remembers about its simulation. It is an object of the schematic, so changes can be undone."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

SIM_ID = "sim"


class Analysis(StrEnum):
    OP = "op"
    DC = "dc"
    AC = "ac"
    TRAN = "tran"

    @property
    def label(self) -> str:
        return {
            Analysis.OP: "Operating point",
            Analysis.DC: "DC sweep",
            Analysis.AC: "AC response",
            Analysis.TRAN: "Over time",
        }[self]


@dataclass(frozen=True, slots=True)
class Probe:
    """A voltage at a pin, or the current into it. Pins stay the same when a net gets another name."""

    kind: str  # "v" or "i"
    symbol: str  # id
    pin: str  # number


@dataclass(frozen=True, slots=True)
class SimSettings:
    analysis: Analysis = Analysis.TRAN
    duration: float = 10e-3  # seconds
    step: float = 0.0  # longest time step; 0 chooses one
    power_on: bool = True  # the supplies come up at the start, instead of having been on for ever
    source: str = ""  # what a DC sweep or an AC response varies: a symbol id, or "net:" and a name
    dc_start: float = 0.0
    dc_stop: float = 5.0
    dc_step: float = 0.05
    ac_start: float = 10.0
    ac_stop: float = 1e6
    ac_points: int = 20  # for each decade
    temperature: float = 27.0  # °C
    #: (net, volts) where the user gave a voltage; None says that the net is not a supply
    supplies: tuple[tuple[str, float | None], ...] = ()
    probes: tuple[Probe, ...] = ()
    models: str = ""  # SPICE models that the user added
    id: str = SIM_ID
