"""SPICE models that the user adds, for example from the maker of a part.

A project can come from somebody else, and ngspice can start programs and write
files when a model text tells it to. So only plain models are let through.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


class ModelError(ValueError):
    """The text cannot be used; the message is meant for the user."""


LARGEST = 500_000  # characters
KINDS = {
    "D": "diode",
    "NPN": "npn",
    "PNP": "pnp",
    "NMOS": "nmos",
    "PMOS": "pmos",
    "VDMOS": "nmos",
    "NJF": "njf",
    "PJF": "pjf",
}
_INNER_KINDS = {*KINDS, "SW", "VSWITCH", "CSW", "ISWITCH", "R", "RES", "C", "CAP", "L", "IND", "LTRA"}
_ELEMENTS = set("RCLKDQMJBEFGHVISWXTZ")
_COMMANDS = {".MODEL", ".SUBCKT", ".ENDS", ".PARAM", ".PARAMS", ".FUNC", ".END"}
_FORBIDDEN = re.compile(r"\bfile\s*=|\bfile\b\s*[\"']|`|\$\(|\bshell\b|\bsystem\b", re.IGNORECASE)
_NAME = re.compile(r"^[A-Za-z0-9][\w.+\-/]*$")


@dataclass(frozen=True, slots=True)
class UserModel:
    name: str
    kind: str  # one of the values of KINDS, or "subckt"
    nodes: tuple[str, ...] = ()  # of a subcircuit, in order


@dataclass(frozen=True, slots=True)
class Library:
    models: tuple[UserModel, ...]
    text: str  # cleaned, ready for the simulator

    def find(self, name: str) -> UserModel | None:
        folded = name.strip().casefold()
        return next((m for m in self.models if m.name.casefold() == folded), None)


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Lines with their continuations joined and comments removed, each with its number."""
    found: list[tuple[int, str]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split(";")[0].split(" $ ")[0].rstrip()
        if not line.strip() or line.lstrip().startswith("*"):
            continue
        line = line.strip()
        if line.startswith("+"):
            if not found:
                raise ModelError(f"Line {number} continues a line that is not there")
            found[-1] = (found[-1][0], f"{found[-1][1]} {line[1:].strip()}")
        else:
            found.append((number, line))
    return found


def read_library(text: str) -> Library:
    """Check a model text. Raises :class:`ModelError` with the line when something is not allowed."""
    if len(text) > LARGEST:
        raise ModelError("The models are too long. Keep only those that the circuit uses")
    if any(ord(c) < 32 and c not in "\t\r\n" for c in text):
        raise ModelError("This is not a text file with SPICE models")
    models: list[UserModel] = []
    lines: list[str] = []
    depth = 0
    for number, line in _logical_lines(text):
        words = line.split()
        first = words[0].upper()
        if _FORBIDDEN.search(line):
            raise ModelError(f"Line {number} refers to a file or a program, which is not allowed")
        if first.startswith("."):
            if first not in _COMMANDS:
                raise ModelError(
                    f"Line {number}: {words[0]} is not allowed in a model. Paste only .model and .subckt parts"
                )
            if first == ".END":
                continue
            if first == ".MODEL":
                match = re.match(r"\.model\s+(\S+)\s+([A-Za-z]+)", line, re.IGNORECASE)
                if not match or match[2].upper() not in _INNER_KINDS:
                    raise ModelError(f"Line {number}: this kind of model is not supported")
                kind = match[2].upper()
                if kind == "VDMOS" and re.search(r"\bpchan\b", line, re.IGNORECASE):
                    kind = "PMOS"
                if depth == 0 and kind in KINDS:
                    models.append(UserModel(match[1], KINDS[kind]))
            elif first == ".SUBCKT":
                if len(words) < 3:
                    raise ModelError(f"Line {number}: the subcircuit has no connections")
                nodes = []
                for word in words[2:]:
                    if "=" in word or word.upper() in ("PARAMS:", "OPTIONAL:"):
                        break
                    nodes.append(word)
                if depth == 0:
                    models.append(UserModel(words[1], "subckt", tuple(nodes)))
                depth += 1
            elif first == ".ENDS":
                depth -= 1
                if depth < 0:
                    raise ModelError(f"Line {number} ends a subcircuit that was not begun")
        elif depth == 0:
            raise ModelError(f"Line {number} is not part of a model. Paste only .model and .subckt parts")
        elif first[0] not in _ELEMENTS:
            raise ModelError(f"Line {number}: elements that begin with {first[0]} are not allowed")
        lines.append(line)
    if depth:
        raise ModelError("A subcircuit has no .ends line")
    names = [m.name.casefold() for m in models]
    if double := next((m.name for m in models if names.count(m.name.casefold()) > 1), None):
        raise ModelError(f"{double} is there twice")
    if bad := next((m.name for m in models if not _NAME.match(m.name)), None):
        raise ModelError(f"“{bad}” is not a usable name for a model")
    return Library(tuple(models), "\n".join(lines))
