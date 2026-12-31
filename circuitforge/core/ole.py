"""Reads the container that older Windows programs keep their data in.

Such a file (compound file, or "OLE storage") is a small file system: sectors
in chains, a directory of named streams, and a second set of short sectors
for small streams. It is described by Microsoft in [MS-CFB]. Only reading is
needed here, and a damaged file must end in :class:`ProjectError`, never in an
endless loop or a huge allocation.
"""

from __future__ import annotations

import struct

from .project import ProjectError

MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_END, _FREE = 0xFFFFFFFE, 0xFFFFFFFF
_NONE = 0xFFFFFFFF


class CompoundFile:
    """The streams of a file, by their path in upper case, such as ``PADS6/DATA``."""

    def __init__(self, data: bytes) -> None:
        if not data.startswith(MAGIC):
            raise ProjectError("The file has another format than its name says")
        if len(data) < 512:
            raise ProjectError("The file is damaged or incomplete")
        self._data = data
        try:
            self._open()
        except (struct.error, IndexError, RecursionError) as error:
            raise ProjectError("The file is damaged") from error

    def _open(self) -> None:
        shift, short_shift = struct.unpack_from("<HH", self._data, 30)
        if shift not in (9, 12) or short_shift != 6:
            raise ProjectError("The file is damaged")
        self._size = 1 << shift
        count, first_dir = struct.unpack_from("<II", self._data, 44)
        self._limit, first_short, _, first_table, tables = struct.unpack_from("<IIIII", self._data, 56)
        most = len(self._data) // self._size + 1
        if count > most or tables > most:
            raise ProjectError("The file is damaged")

        numbers = f"<{self._size // 4}I"
        listed = list(struct.unpack_from("<109I", self._data, 76))
        table = first_table
        for _ in range(tables):
            if table >= _END:
                break
            entries = struct.unpack(numbers, self._sector(table))
            listed += entries[:-1]
            table = entries[-1]
        self._next: list[int] = []
        for sector in listed[:count]:
            if sector < _END:
                self._next += struct.unpack(numbers, self._sector(sector))
        directory = self._chain(first_dir)
        shorts = self._chain(first_short) if first_short < _END else b""
        self._next_short = struct.unpack(f"<{len(shorts) // 4}I", shorts[: len(shorts) // 4 * 4])

        #: path -> (first sector, length)
        self._streams: dict[str, tuple[int, int]] = {}
        self._entries = [directory[i : i + 128] for i in range(0, len(directory) - 127, 128)]
        if not self._entries:
            raise ProjectError("The file is damaged")
        root = self._entries[0]
        start, length = struct.unpack_from("<II", root, 116)
        self._short = self._chain(start)[:length] if length else b""
        self._walk(struct.unpack_from("<I", root, 76)[0])

    def _sector(self, number: int) -> bytes:
        start = (number + 1) * self._size
        found = self._data[start : start + self._size]
        if len(found) < self._size:  # the last sector may be cut off
            if not found:
                raise ProjectError("The file is damaged or incomplete")
            found += bytes(self._size - len(found))
        return found

    def _chain(self, sector: int) -> bytes:
        parts: list[bytes] = []
        for _ in range(len(self._next) + 1):
            if sector >= _END:
                return b"".join(parts)
            parts.append(self._sector(sector))
            sector = self._next[sector]
        raise ProjectError("The file is damaged")

    def _short_chain(self, sector: int) -> bytes:
        parts: list[bytes] = []
        for _ in range(len(self._next_short) + 1):
            if sector >= _END:
                return b"".join(parts)
            parts.append(self._short[sector * 64 : sector * 64 + 64])
            sector = self._next_short[sector]
        raise ProjectError("The file is damaged")

    def _walk(self, first: int) -> None:
        """Every entry of the directory once. Each folder holds a tree of entries."""
        waiting = [(first, "")]
        seen: set[int] = set()
        while waiting:
            index, above = waiting.pop()
            if index == _NONE or index in seen or index >= len(self._entries):
                continue
            seen.add(index)
            entry = self._entries[index]
            length, kind = struct.unpack_from("<HB", entry, 64)
            left, right, child = struct.unpack_from("<III", entry, 68)
            start, size = struct.unpack_from("<II", entry, 116)
            path = above + entry[: max(0, min(length, 64) - 2)].decode("utf-16-le", "replace").upper()
            waiting += [(left, above), (right, above)]
            if kind == 1:
                waiting.append((child, path + "/"))
            elif kind == 2:
                self._streams[path] = (start, size)

    def __contains__(self, path: str) -> bool:
        return path.upper() in self._streams

    @property
    def names(self) -> list[str]:
        return sorted(self._streams)

    def read(self, path: str) -> bytes:
        """The content of a stream, or nothing when the file does not have it."""
        found = self._streams.get(path.upper())
        if found is None:
            return b""
        start, size = found
        if not size:
            return b""
        try:
            data = self._short_chain(start) if size < self._limit else self._chain(start)
        except IndexError as error:
            raise ProjectError("The file is damaged") from error
        if len(data) < size:
            raise ProjectError("The file is damaged or incomplete")
        return data[:size]


__all__ = ["MAGIC", "CompoundFile"]
