"""Finds ngspice and runs it. It is a program of its own, so nothing in it can bring the application down."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .raw import Raw, RawError, read_raw

LARGEST_RESULT = 600_000_000  # bytes
MISSING = (
    "The simulator ngspice was not found. The Windows program brings it along. Elsewhere, install ngspice, "
    "or choose the program under Engine in the simulation panel."
)


class SimulationError(Exception):
    """It did not work; the message is meant for the user."""

    def __init__(self, text: str, log: str = "") -> None:
        super().__init__(text)
        self.log = log


class Stopped(SimulationError):
    pass


def find_engine(chosen: str = "") -> Path | None:
    """The program to use: the user's choice, the one that comes along, or an installed one."""
    if chosen:
        path = Path(chosen)
        return path if path.is_file() else None
    name = "ngspice_con.exe" if sys.platform == "win32" else "ngspice"
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2] / "build"))
    for path in (root / "ngspice" / "bin" / name, Path("C:/Spice64/bin/ngspice_con.exe")):
        if path.is_file():
            return path
    found = shutil.which("ngspice_con") or shutil.which("ngspice")
    return Path(found) if found else None


def _quiet() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _environment(engine: Path) -> dict[str, str]:
    env = dict(os.environ)
    # A packaged program changes this for itself, and other programs would then load its libraries.
    if (original := env.pop("LD_LIBRARY_PATH_ORIG", None)) is not None:
        env["LD_LIBRARY_PATH"] = original
    elif getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
    share = engine.parent.parent / "share" / "ngspice"
    if (share / "scripts" / "spinit").is_file():
        env["SPICE_LIB_DIR"] = str(share)
        env["SPICE_SCRIPTS"] = str(share / "scripts")
    env.setdefault("OMP_NUM_THREADS", "2")
    return env


@cache
def engine_version(engine: Path) -> str:
    """For example "ngspice-47", or an empty text when the program is something else."""
    try:
        done = subprocess.run(
            [str(engine), "--version"],
            capture_output=True,
            timeout=20,
            stdin=subprocess.DEVNULL,
            env=_environment(engine),
            **_quiet(),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    return next((w for w in text.split() if w.startswith("ngspice-")), "")


@dataclass(slots=True)
class Run:
    raw: Raw
    log: str
    seconds: float


def run_engine(
    engine: Path,
    deck: str,
    stop: threading.Event | None = None,
    limit: float = 120.0,
    pspice: bool = False,
    moving: bool = False,
) -> Run:
    """Calculate one circuit, which is ``moving`` when it is calculated over time. ``pspice`` accepts the dialect that most makers of parts use for their models."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="circuitforge-sim-", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        (folder / "circuit.cir").write_text(deck, encoding="ascii", errors="replace", newline="\n")
        # Taking the place of the user's own start file keeps results the same on every computer.
        (folder / ".spiceinit").write_text(
            ("set ngbehavior=ps\n" if pspice else "")
            + "unset filetype\nset filetype=binary\n"
            # Without this, a snapshot of a circuit that is still moving could pass for a steady state.
            + ("" if moving else "optran 1 1 1 0 0 0\n"),
            encoding="ascii",
        )
        result, log = folder / "result.raw", folder / "log.txt"
        with log.open("wb") as stream:
            try:
                process = subprocess.Popen(
                    [str(engine), "-b", "-r", "result.raw", "circuit.cir"],
                    cwd=folder,
                    stdin=subprocess.DEVNULL,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    env=_environment(engine),
                    **_quiet(),
                )
            except OSError as exc:
                raise SimulationError(f"The simulator could not be started: {exc.strerror or exc}") from exc
            reason = ""
            while process.poll() is None:
                try:
                    process.wait(0.05)
                except subprocess.TimeoutExpired:
                    pass
                if stop is not None and stop.is_set():
                    reason = "stopped"
                elif time.monotonic() - started > limit:
                    reason = "time"
                elif result.exists() and result.stat().st_size > LARGEST_RESULT:
                    reason = "size"
                if reason:
                    process.kill()
                    process.wait()
                    break
        text = log.read_text(encoding="utf-8", errors="replace")
        if reason == "stopped":
            raise Stopped("Stopped")
        if reason == "time":
            raise SimulationError(
                f"The calculation was ended after {limit:.0f} seconds. Use a shorter duration or a longer time step",
                text,
            )
        if reason == "size":
            raise SimulationError("The result became too large. Use a shorter duration or a longer time step", text)
        data = result.read_bytes() if result.exists() else b""
    try:
        raw = read_raw(data)
    except (RawError, ValueError) as exc:
        raise SimulationError("The simulator could not calculate this circuit", text) from exc
    if process.returncode:
        raise SimulationError("The simulator ended with an error", text)
    return Run(raw, text, time.monotonic() - started)
