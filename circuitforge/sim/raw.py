"""Reads the result files of ngspice."""

from __future__ import annotations

import sys
from array import array
from dataclasses import dataclass


class RawError(ValueError):
    """The result file is not complete."""


@dataclass(slots=True)
class Raw:
    title: str  # of the analysis
    names: list[str]
    columns: list[array]  # of floats
    imaginary: list[array] | None  # for an AC response

    def column(self, name: str) -> array:
        return self.columns[self.names.index(name)]


def read_raw(data: bytes) -> Raw:
    """The first result in a file."""
    for mark in (b"Binary:", b"Values:"):
        at = data.find(b"\n" + mark)
        if at >= 0:
            break
    else:
        raise RawError("The simulator wrote no results")
    end = data.index(b"\n", at + 1) + 1
    title, names, points, complex_ = "", [], 0, False
    reading = False
    for line in data[:at].decode("utf-8", "replace").splitlines():
        key, _, text = line.partition(":")
        if reading:
            words = line.split()
            if len(words) >= 3 and words[0].isdigit():
                names.append(words[1].casefold())
                continue
        text = text.strip()
        match key:
            case "Plotname":
                title = text
            case "Flags":
                complex_ = "complex" in text
            case "No. Points":
                points = int(text.split()[0])
            case "Variables":
                reading = True
    width = len(names) * (2 if complex_ else 1)
    if not names or not points:
        raise RawError("The simulator wrote no results")
    if mark == b"Binary:":
        body = data[end : end + 8 * width * points]
        if len(body) < 8 * width * points:
            raise RawError("The result file is not complete")
        numbers = array("d")
        numbers.frombytes(body)
        if sys.byteorder != "little":
            numbers.byteswap()
    else:
        numbers = array("d")
        for line in data[end:].decode("ascii", "replace").splitlines():
            words = line.replace(",", " ").split()
            if len(words) > (2 if complex_ else 1):
                words = words[1:]  # the first row of a point begins with its number
            numbers.extend(float(w) for w in words)
            if len(numbers) >= width * points:
                break
        if len(numbers) < width * points:
            raise RawError("The result file is not complete")
    if complex_:
        real = [numbers[2 * k :: width] for k in range(len(names))]
        return Raw(title, names, real, [numbers[2 * k + 1 :: width] for k in range(len(names))])
    return Raw(title, names, [numbers[k::width] for k in range(len(names))], None)
