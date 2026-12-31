"""Makes small Altium files for the tests. Nothing here comes from a real project."""

from __future__ import annotations

import struct
from pathlib import Path

FREE, END = 0xFFFFFFFF, 0xFFFFFFFE
NOTHING = 0xFFFF
TOP, BOTTOM, OVERLAY, BOTTOM_OVERLAY, KEEPOUT, EVERY = 1, 32, 33, 34, 56, 74


# -- the container ---------------------------------------------------------------------------


def ole(streams: dict[str, bytes]) -> bytes:
    """A compound file. Short streams go into the short sectors, as Windows does it."""
    table: list[int] = []
    sectors: list[bytes] = []

    def chain(data: bytes) -> int:
        if not data:
            return END
        first = len(sectors)
        for at in range(0, len(data), 512):
            sectors.append(data[at : at + 512].ljust(512, b"\0"))
            table.append(len(sectors))
        table[-1] = END
        return first

    short, shorts = b"", []
    entries: list[list] = [["Root Entry", 5, FREE, FREE, 0, 0]]  # name, kind, right, child, start, size
    folders: dict[str, int] = {}

    def add(name: str, kind: int, parent: int, start: int = 0, size: int = 0) -> int:
        entries.append([name, kind, entries[parent][3], FREE, start, size])
        entries[parent][3] = len(entries) - 1
        return len(entries) - 1

    for path, data in streams.items():
        folder, _, name = path.rpartition("/")
        parent = 0
        if folder:
            parent = folders[folder] if folder in folders else folders.setdefault(folder, add(folder, 1, 0))
        if len(data) >= 4096:
            start = chain(data)
        else:
            start = len(short) // 64 if data else END
            pieces = (len(data) + 63) // 64
            shorts += [start + i + 1 for i in range(pieces)]
            if pieces:
                shorts[-1] = END
            short += data.ljust(pieces * 64, b"\0")
        add(name, 2, parent, start, len(data))
    entries[0][4:] = [chain(short), len(short)]
    first_short = chain(struct.pack(f"<{len(shorts)}I", *shorts).ljust((len(shorts) * 4 + 511) // 512 * 512, b"\xff"))
    directory = b""
    for name, kind, right, child, start, size in entries:
        raw = name.encode("utf-16-le")
        directory += raw.ljust(64, b"\0") + struct.pack("<HBB3I", len(raw) + 2, kind, 1, FREE, right, child)
        directory += bytes(36) + struct.pack("<IQ", start, size)
    first_dir = chain(directory)
    count = 1
    while len(table) + count > count * 128:
        count += 1
    places = list(range(len(table), len(table) + count))
    table += [0xFFFFFFFD] * count
    table += [FREE] * (count * 128 - len(table))
    header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16) + struct.pack("<5H", 0x3E, 3, 0xFFFE, 9, 6) + bytes(10)
    header += struct.pack("<9I", count, first_dir, 0, 4096, first_short, 1, END, 0, 0)[:32]
    header += struct.pack("<109I", *places, *[FREE] * (109 - count))
    return header + b"".join(sectors) + struct.pack(f"<{len(table)}I", *table)


def record(**values: object) -> bytes:
    """``LOCATION_X`` is written as ``LOCATION.X``."""
    names = {k.replace("LOCATION_", "LOCATION.").replace("CORNER_", "CORNER."): v for k, v in values.items()}
    text = "".join(f"|{k}={v}" for k, v in names.items()).encode("latin-1") + b"\0"
    return struct.pack("<I", len(text)) + text


# -- a board, in mil --------------------------------------------------------------------------


def units(mil: float) -> int:
    return round(mil * 10_000)


def start(layer: int, net: int = NOTHING, part: int = NOTHING, polygon: int = NOTHING, flags: int = 4, kind: int = 0):
    return struct.pack("<BBBHHHI", layer, flags, kind, net, polygon, part, 0)


def piece(data: bytes) -> bytes:
    return struct.pack("<I", len(data)) + data


def points(*values: float) -> bytes:
    return struct.pack(f"<{len(values)}i", *(units(v) for v in values))


def track(layer, x0, y0, x1, y1, width, **more) -> bytes:
    return b"\x04" + piece(start(layer, **more) + points(x0, y0, x1, y1, width) + bytes(4))


def arc(layer, x, y, radius, first, last, width, **more) -> bytes:
    return b"\x01" + piece(
        start(layer, **more) + points(x, y, radius) + struct.pack("<dd", first, last) + points(width) + bytes(4)
    )


def via(x, y, size, hole, net=NOTHING, ends=(1, 32)) -> bytes:
    return b"\x03" + piece(start(EVERY, net) + points(x, y, size, hole) + bytes(ends) + bytes(40))


def pad(name, x, y, width, height, shape=2, layer=TOP, hole=0.0, turn=0.0, stack=b"", mode=0, plated=1, **more):
    own = start(layer, **more) + points(x, y, *(width, height) * 3, hole) + bytes((shape,) * 3)
    own += struct.pack("<dBBB", turn, plated, 0, mode) + bytes(60)
    label = name.encode()
    return b"\x02" + b"".join(piece(p) for p in (bytes([len(label)]) + label, b"\0", b"\0", b"\0", own, stack))


def stack(hole_shape=0, slot=0.0, offset=(0.0, 0.0), corner: int | None = None) -> bytes:
    """What a pad has beyond the simple ones."""
    data = bytes(262) + bytes([hole_shape]) + points(slot) + bytes(8)
    data += points(*[offset[0]] * 32) + points(*[offset[1]] * 32) + b"\0"
    return data + bytes([1 if corner is None else 9]) * 32 + bytes([corner or 0]) * 32


def text(words, layer, x, y, height, turn=0.0, mirrored=0, comment=0, designator=0, index=0, **more) -> bytes:
    own = start(layer, **more) + points(x, y, height) + struct.pack("<HdB", 0, turn, mirrored) + points(8)
    own += (
        bytes((comment, designator, 0, 0, 0, 0)) + bytes(64) + b"\0" + bytes(4) + struct.pack("<I", index) + bytes(20)
    )
    return b"\x05" + piece(own) + piece(bytes([len(words)]) + words.encode("latin-1"))


def fill(layer, x0, y0, x1, y1, turn=0.0, **more) -> bytes:
    return b"\x06" + piece(start(layer, **more) + points(x0, y0, x1, y1) + struct.pack("<d", turn) + bytes(8))


def region(layer, corners, about="KIND=0", **more) -> bytes:
    own = start(layer, **more) + bytes(5)
    words = f"|{about}\0".encode()
    own += struct.pack("<I", len(words)) + words + struct.pack("<I", len(corners))
    return b"\x0b" + piece(own + b"".join(struct.pack("<dd", units(x), units(y)) for x, y in corners))


def corners(*places, arcs: dict | None = None) -> dict[str, object]:
    """The corners of an outline. ``arcs`` has center, radius and angles by the number of the corner."""
    found: dict[str, object] = {}
    for i, (x, y) in enumerate(places):
        cx, cy, r, first, last = (arcs or {}).get(i, (0, 0, 0, 0, 0))
        found |= {f"KIND{i}": int(bool(r)), f"VX{i}": f"{x}mil", f"VY{i}": f"{y}mil", f"CX{i}": f"{cx}mil"}
        found |= {f"CY{i}": f"{cy}mil", f"SA{i}": f" {first:.14E}", f"EA{i}": f" {last:.14E}", f"R{i}": f"{r}mil"}
    return found


def rule(kind, name, first="All", **values) -> bytes:
    base = {"RULEKIND": kind, "NAME": name, "ENABLED": "TRUE", "PRIORITY": 1 if first != "All" else 2}
    return b"\0\0" + record(**base, SCOPE1EXPRESSION=first, SCOPE2EXPRESSION="All", **values)


def component(x, y, pattern, turn=0, layer="TOP", path="", **more) -> bytes:
    return record(
        LAYER=layer, X=f"{x}mil", Y=f"{y}mil", PATTERN=pattern, ROTATION=f" {turn:.14E}", SOURCEUNIQUEID=path, **more
    )


def board(streams: dict[str, bytes], edge: dict[str, object], layers=(1, 32), **info) -> bytes:
    """``streams`` by short names such as ``TRACKS6``."""
    chain = {f"LAYER{a}NEXT": b for a, b in zip(layers, (*layers[1:], 0), strict=True)}
    found = {"FileHeader": b"\x15\0\0\0\x14PCB 5.0 Binary File", "Board6/Data": record(**info, **chain, **edge)}
    for name, data in streams.items():
        found[f"{name}/Data"] = data
    return ole(found)


# -- a sheet, in steps of 10 mil ---------------------------------------------------------------


class Sheet:
    """Collects the records of a sheet. Every method returns the index of what it adds."""

    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []
        self.more: list[dict[str, object]] = []

    def add(self, kind: int, **values: object) -> int:
        self.records.append({"RECORD": kind, **values})
        return len(self.records) - 1

    def extra(self, kind: int, **values: object) -> int:
        self.more.append({"RECORD": kind, "OWNERINDEXADDITIONALLIST": "T", **values})
        return len(self.more) - 1

    def part(self, ref, value, x, y, pins, key="", footprint="", pad_map=None, unit=1, units=1, library="RES") -> int:
        """``pins``: (number, name, dx, dy, direction, length, electrical, hidden net)"""
        index = self.add(
            1, LIBREFERENCE=library, LOCATION_X=x, LOCATION_Y=y, UNIQUEID=key, CURRENTPARTID=unit, PARTCOUNT=units + 1
        )
        own = {"OWNERINDEX": index}
        self.add(14, **own, OWNERPARTID=unit, LOCATION_X=x - 5, LOCATION_Y=y - 5, CORNER_X=x + 5, CORNER_Y=y + 5)
        for number, name, dx, dy, way, length, kind, supply in pins:
            hidden = {"HIDDENNETNAME": supply} if supply else {}
            look = way | 0x18 | (4 if supply else 0)
            place = {"LOCATION_X": x + dx, "LOCATION_Y": y + dy, "PINLENGTH": length}
            self.add(
                2, **own, OWNERPARTID=unit, **place, PINCONGLOMERATE=look, ELECTRICAL=kind,
                DESIGNATOR=number, NAME=name, **hidden,
            )  # fmt: skip
        self.add(34, **own, OWNERPARTID=-1, TEXT=ref, NAME="Designator")
        self.add(41, **own, OWNERPARTID=-1, TEXT="=Value", NAME="Comment")
        self.add(41, **own, OWNERPARTID=-1, TEXT=value, NAME="Value")
        if footprint:
            models = self.add(44, **own)
            model = self.add(45, OWNERINDEX=models, MODELNAME=footprint, MODELTYPE="PCBLIB", ISCURRENT="T")
            maps = self.add(46, OWNERINDEX=model)
            for pin, pads in (pad_map or {}).items():
                listed = {f"DESIMP{i}": p for i, p in enumerate(pads)}
                self.add(47, OWNERINDEX=maps, DESINTF=pin, DESIMPCOUNT=len(pads), **listed)
        return index

    def two(self, ref, value, x, y, key="", **more) -> int:
        """A resistor from ``x - 20`` to ``x + 20``."""
        pins = [("1", "1", -10, 0, 2, 10, 4, ""), ("2", "2", 10, 0, 0, 10, 4, "")]
        return self.part(ref, value, x, y, pins, key, **more)

    def wire(self, *places, kind=27) -> int:
        spots = {f"{axis}{i}": v for i, p in enumerate(places, 1) for axis, v in zip("XY", p, strict=True)}
        if kind == 218:
            return self.extra(kind, LOCATIONCOUNT=len(places), **spots)
        return self.add(kind, LOCATIONCOUNT=len(places), **spots)

    def label(self, words, x, y) -> int:
        return self.add(25, TEXT=words, LOCATION_X=x, LOCATION_Y=y)

    def power(self, words, x, y, style=2, turn=1) -> int:
        return self.add(17, TEXT=words, LOCATION_X=x, LOCATION_Y=y, STYLE=style, ORIENTATION=turn)

    def port(self, words, x, y, width=40, **more) -> int:
        return self.add(18, NAME=words, LOCATION_X=x, LOCATION_Y=y, WIDTH=width, STYLE=3, **more)

    def sheet(self, name, file, x, y, entries, key) -> int:
        """A symbol for another sheet, 100 by 100 steps. ``entries``: (name, side, steps of 100 mil from the top)"""
        index = self.add(15, LOCATION_X=x, LOCATION_Y=y, XSIZE=100, YSIZE=100, UNIQUEID=key)
        for words, side, aside in entries:
            self.add(16, OWNERINDEX=index, NAME=words, SIDE=side, DISTANCEFROMTOP=aside)
        self.add(32, OWNERINDEX=index, TEXT=name)
        self.add(33, OWNERINDEX=index, TEXT=file)
        return index

    def connector(self, x, y, names) -> int:
        """A harness connector 40 by 100 steps, with its bundle on the left and the wires on the right."""
        index = self.extra(215, LOCATION_X=x, LOCATION_Y=y, XSIZE=40, YSIZE=100, PRIMARYCONNECTIONPOSITION=50)
        for i, name in enumerate(names, 1):
            self.extra(216, OWNERINDEX=index, NAME=name, SIDE=1, DISTANCEFROMTOP=i)
        return index

    def data(self) -> bytes:
        head = record(HEADER="Protel for Windows - Schematic Capture Binary File Version 5.0", WEIGHT=len(self.records))
        streams = {"FileHeader": head + b"".join(record(**r) for r in self.records), "Storage": record(HEADER="Icon")}
        streams["Additional"] = head + b"".join(record(**r) for r in self.more)
        return ole(streams)

    def text(self) -> bytes:
        """The same sheet as a text file."""
        lines = [record(HEADER="Protel for Windows - Schematic Capture Ascii File Version 5.0")]
        lines += [record(**r) for r in self.records]
        return b"\r\n".join(line[4:-1] for line in lines)


def project(folder: Path, files: dict[str, bytes | Sheet], mode=0, name="Demo.PrjPcb", listed=()) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["[Design]", "Version=1.0", f"HierarchyMode={mode}"]
    for i, file in enumerate((*files, *listed), 1):
        lines += [f"[Document{i}]", "DocumentPath=" + file.replace("/", "\\")]
    for file, content in files.items():
        target = folder / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.data() if isinstance(content, Sheet) else content)
    path = folder / name
    path.write_bytes("\r\n".join(lines).encode())
    return path


# -- a small project ---------------------------------------------------------------------------


def demo_sheet() -> Sheet:
    sheet = Sheet()
    sheet.two("R1", "10k", 200, 200, "AAAA", footprint="R0603")
    pins = [
        ("A", "R\\S\\T\\", -10, 0, 2, 10, 0, ""),
        ("K", "OUT", 10, 0, 0, 10, 2, ""),
        ("G", "", 0, -10, 3, 10, 7, "GND"),
    ]
    sheet.part("U1", "Driver", 300, 200, pins, "BBBB", "SOT", {"A": ["1"], "K": ["2", "4"], "G": ["3"]}, library="DRV")
    sheet.wire((220, 200), (280, 200))
    sheet.label("MID", 240, 200)
    sheet.wire((180, 200), (180, 240))
    sheet.power("VCC", 180, 240)
    sheet.wire((320, 200), (360, 200))
    sheet.label("O\\U\\T\\", 330, 200)
    return sheet


def demo_board(**more: bytes) -> bytes:
    """R1 on top, U1 on the bottom. The nets are VCC, MID, GND and OUT."""
    nets = b"".join(record(NAME=n) for n in ("VCC", "MID", "GND", "O\\U\\T\\"))
    parts = component(1300, 1500, "R0603", 90, path="\\AAAA", NAMEON="TRUE")
    parts += component(1700, 1500, "SOT", 0, "BOTTOM", path="\\BBBB", NAMEON="FALSE")
    pads = pad("2", 1300, 1530, 30, 40, net=1, part=0, turn=90) + pad("1", 1300, 1470, 30, 40, net=0, part=0, turn=90)
    for name, x, y, net in (("1", 1740, 1450, 1), ("2", 1660, 1450, 3), ("3", 1740, 1550, 2), ("4", 1660, 1550, 3)):
        pads += pad(name, x, y, 40, 20, 1, BOTTOM, net=net, part=1, stack=stack(corner=50))
    pads += pad("", 1100, 1100, 120, 120, 1, EVERY, 120, plated=0)
    streams = {
        "Nets6": nets,
        "Components6": parts,
        "Pads6": pads,
        "Tracks6": track(TOP, 1300, 1530, 1300, 1600, 10, net=1)
        + track(OVERLAY, 1280, 1500, 1320, 1500, 6, part=0)
        + track(TOP, 1000, 1000, 1100, 1000, 10, net=2, polygon=0)
        + track(KEEPOUT, 1000, 1000, 1100, 1000, 10),
        "Arcs6": arc(TOP, 1400, 1600, 100, 90, 180, 10, net=1) + arc(BOTTOM_OVERLAY, 1700, 1500, 10, 0, 360, 6, part=1),
        "Vias6": via(1400, 1700, 40, 20, 1),
        "Texts6": text("R1", OVERLAY, 1340, 1480, 40, designator=1, part=0)
        + text("10k", OVERLAY, 1340, 1420, 40, comment=1, part=0, index=1)
        + text("HI", OVERLAY, 1500, 1200, 60, index=2),
        "WideStrings6": struct.pack("<2I", 2, 6) + "Hé\0".encode("utf-16-le"),
        "Polygons6": record(
            LAYER="BOTTOM", NET=2, HATCHSTYLE="Solid", REMOVEDEAD="TRUE", POURINDEX=0,
            **corners((1050, 1050), (1950, 1050), (1950, 1950), (1050, 1950)),
        ),
        "Regions6": region(TOP, [(1800, 1800), (1900, 1800), (1900, 1900)], net=2),
        "Rules6": rule("Clearance", "Clearance", GAP="8mil")
        + rule("Clearance", "Wide", "InNetClass('Power')", GAP="20mil")
        + rule("Width", "Width", MINLIMIT="6mil")
        + rule("Width", "Odd", "InComponent('U1')", MINLIMIT="9mil")
        + rule("PolygonConnect", "Connect", CONNECTSTYLE="Direct")
        + rule("SolderMaskExpansion", "Mask", EXPANSION="4mil"),
        "Classes6": record(NAME="Power", KIND=0, M0="VCC", M1="GND"),
    }  # fmt: skip
    edge = corners(
        (1000, 1000), (1900, 1000), (2000, 1100), (2000, 2000), (1000, 2000), arcs={1: (1900, 1100, 100, 270, 0)}
    )
    return board({**streams, **more}, edge)
