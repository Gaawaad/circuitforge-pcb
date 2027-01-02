"""Soft shadows of the parts on the board, painted once and kept until something moves."""

from __future__ import annotations

from array import array
from collections.abc import Callable

from PySide6.QtCore import QSize
from PySide6.QtGui import QMatrix4x4, QOpenGLFunctions, QVector2D
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLShaderProgram

from ..core.geometry import BBox
from .look3d import LAMP

PER_MM, LARGEST = 12.0, 1024
#: How soft the two shadows are, in millimetres, and up to which height something counts as close to the board.
NEAR, WIDE, LOW = 0.3, 0.9, 1.2
_COLOR, _TRIANGLES, _FLOAT = 0x4000, 0x0004, 0x1406
_TEXTURE_2D, _LINEAR, _CLAMP = 0x0DE1, 0x2601, 0x812F


def flattened(box: BBox, thickness: float, side: int, high: float, leaning: bool) -> QMatrix4x4:
    """Everything above one side of the board, pressed onto a picture of it. ``side`` is 1 for the top, -1 below."""
    x0, y0, x1, y1 = (v / 1e6 for v in box)
    kx, ky = 2 / max(x1 - x0, 1e-3), 2 / max(y1 - y0, 1e-3)
    # height above the board = side * z - thickness / 2
    ax, ay = (-LAMP[0] / LAMP[2], -LAMP[1] / LAMP[2]) if leaning else (0.0, 0.0)
    half = thickness / 2
    return QMatrix4x4(
        *(kx, 0, kx * ax * side, -1 - kx * (x0 + ax * half)),
        *(0, ky, ky * ay * side, -1 - ky * (y0 + ay * half)),
        *(0, 0, 2 * side / high, -1 - 2 * half / high),
        *(0, 0, 0, 1),
    )


def screen() -> QOpenGLBuffer:
    """Two triangles that fill a picture."""
    buffer = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
    buffer.create()
    buffer.bind()
    raw = array("f", (-1, -1, 1, -1, 1, 1, -1, -1, 1, 1, -1, 1)).tobytes()
    buffer.allocate(raw, len(raw))
    buffer.release()
    return buffer


class Shadows:
    """The shadows on one side."""

    def __init__(self) -> None:
        self.key: object = None
        self._picture: QOpenGLFramebufferObject | None = None

    @property
    def texture(self) -> int:
        return self._picture.texture() if self._picture else 0

    def forget(self) -> None:
        self._picture, self.key = None, None

    def paint(
        self,
        gl: QOpenGLFunctions,
        box: BBox,
        thickness: float,
        side: int,
        cast: QOpenGLShaderProgram,
        blur: QOpenGLShaderProgram,
        corners: QOpenGLBuffer,
        draw_parts: Callable[[], None],
    ) -> bool:
        w, h = max((box[2] - box[0]) / 1e6, 0.1), max((box[3] - box[1]) / 1e6, 0.1)
        scale = min(PER_MM, LARGEST / max(w, h))
        size = QSize(max(8, round(w * scale)), max(8, round(h * scale)))
        first, second = QOpenGLFramebufferObject(size), QOpenGLFramebufferObject(size)
        if not first.isValid() or not second.isValid():
            return False
        gl.glViewport(0, 0, size.width(), size.height())
        first.bind()
        gl.glClearColor(0, 0, 0, 1)
        gl.glClear(_COLOR)
        cast.bind()
        for leaning, high in ((True, 200.0), (False, LOW)):
            gl.glColorMask(leaning, not leaning, False, False)
            cast.setUniformValue(cast.uniformLocation("onto"), flattened(box, thickness, side, high, leaning))
            draw_parts()
        gl.glColorMask(True, True, True, True)
        cast.release()
        for target, source, (dx, dy) in ((second, first, (1 / w, 0.0)), (first, second, (0.0, 1 / h))):
            target.bind()
            blur.bind()
            gl.glActiveTexture(0x84C0)
            self._use(gl, source.texture())
            blur.setUniformValue1i(blur.uniformLocation("picture"), 0)
            # 13 samples reach 2.4 times the softness to each side
            blur.setUniformValue(blur.uniformLocation("near"), QVector2D(dx, dy) * (NEAR * 0.4))
            blur.setUniformValue(blur.uniformLocation("wide"), QVector2D(dx, dy) * (WIDE * 0.4))
            paint_screen(gl, blur, corners)
            blur.release()
        first.release()
        self._picture = first
        self._use(gl, first.texture())
        gl.glBindTexture(_TEXTURE_2D, 0)
        return True

    @staticmethod
    def _use(gl: QOpenGLFunctions, texture: int) -> None:
        gl.glBindTexture(_TEXTURE_2D, texture)
        for name, value in ((0x2801, _LINEAR), (0x2800, _LINEAR), (0x2802, _CLAMP), (0x2803, _CLAMP)):
            gl.glTexParameteri(_TEXTURE_2D, name, value)


def paint_screen(gl: QOpenGLFunctions, program: QOpenGLShaderProgram, corners: QOpenGLBuffer) -> None:
    """Fill the picture with the program that is bound."""
    corners.bind()
    program.enableAttributeArray(0)
    program.setAttributeBuffer(0, _FLOAT, 0, 2, 8)
    gl.glDrawArrays(_TRIANGLES, 0, 6)
    program.disableAttributeArray(0)
    corners.release()
