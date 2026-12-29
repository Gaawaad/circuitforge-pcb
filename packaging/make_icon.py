"""Writes circuitforge.ico from the icon drawn in the application."""

import os
import struct
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QByteArray
from PySide6.QtWidgets import QApplication

from circuitforge.ui.theme import app_icon

SIZES = (16, 24, 32, 48, 64, 128, 256)

app = QApplication([])
images = []
for size in SIZES:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    app_icon().pixmap(size, size).toImage().save(buffer, "PNG")
    images.append(bytes(data.data()))

header = struct.pack("<HHH", 0, 1, len(images))
offset = len(header) + 16 * len(images)
entries = b""
for size, image in zip(SIZES, images, strict=True):
    entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(image), offset)
    offset += len(image)
Path(__file__).with_name("circuitforge.ico").write_bytes(header + entries + b"".join(images))
