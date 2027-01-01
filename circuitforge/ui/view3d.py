"""Draws the board with its parts in 3D, using OpenGL 2.1 or OpenGL ES 2."""

from __future__ import annotations

import logging
import math
from array import array
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QKeyEvent,
    QMatrix4x4,
    QMouseEvent,
    QOpenGLFunctions,
    QPainter,
    QVector3D,
    QWheelEvent,
)
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from ..core.fabrication import holes
from ..core.geometry import BBox, bbox_of
from ..core.meshes import Mesh
from ..core.model import Board, Component, FootprintDef, Layer, Outline
from .board_image import SUBSTRATE, board_image

log = logging.getLogger("circuitforge")

GL_DEPTH_TEST, GL_BLEND, GL_TRIANGLES, GL_FLOAT = 0x0B71, 0x0BE2, 0x0004, 0x1406
GL_COLOR_DEPTH = 0x4000 | 0x0100
GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA = 0x0302, 0x0303
STRIDE = 9 * 4

_VERTEX = """
attribute highp vec3 position; attribute mediump vec3 color; attribute mediump vec3 normal;
uniform highp mat4 model; uniform highp mat4 view; uniform highp mat4 projection;
varying mediump vec3 tone; varying mediump vec3 facing; varying highp vec3 place;
void main() {
    highp vec4 at = view * model * vec4(position, 1.0);
    tone = color; place = at.xyz; facing = (view * model * vec4(normal, 0.0)).xyz;
    gl_Position = projection * at;
}"""
_FRAGMENT = """
#ifdef GL_ES
precision mediump float;
#endif
varying vec3 tone; varying vec3 facing; varying highp vec3 place;
uniform vec4 tint;
void main() {
    vec3 n = normalize(facing); vec3 eye = normalize(-place);
    if (dot(n, eye) < 0.0) n = -n;
    float side = max(dot(n, normalize(vec3(0.35, 0.7, 0.75))), 0.0);
    float shine = pow(max(dot(n, normalize(eye + vec3(0.25, 0.5, 0.6))), 0.0), 24.0);
    vec3 lit = mix(tone, tint.rgb, tint.a < 1.0 ? 1.0 : 0.0) * (0.42 + 0.62 * side) + vec3(0.10 * shine);
    gl_FragColor = vec4(lit, tint.a);
}"""
_FACE_VERTEX = """
attribute highp vec3 position; attribute highp vec2 spot;
uniform highp mat4 view; uniform highp mat4 projection; uniform highp vec3 up;
varying highp vec2 uv; varying mediump vec3 facing; varying highp vec3 place;
void main() {
    highp vec4 at = view * vec4(position, 1.0);
    uv = spot; place = at.xyz; facing = (view * vec4(up, 0.0)).xyz;
    gl_Position = projection * at;
}"""
_FACE_FRAGMENT = """
#ifdef GL_ES
precision mediump float;
#endif
varying highp vec2 uv; varying vec3 facing; varying highp vec3 place;
uniform sampler2D picture;
void main() {
    vec4 c = texture2D(picture, uv);
    if (c.a < 0.5) discard;
    vec3 n = normalize(facing); vec3 eye = normalize(-place);
    if (dot(n, eye) < 0.0) n = -n;
    float side = max(dot(n, normalize(vec3(0.35, 0.7, 0.75))), 0.0);
    float shine = pow(max(dot(n, normalize(eye + vec3(0.25, 0.5, 0.6))), 0.0), 40.0);
    gl_FragColor = vec4(c.rgb / c.a * (0.5 + 0.55 * side) + vec3(0.12 * shine), 1.0);
}"""


def with_normals(mesh: Mesh) -> array:
    """The numbers of a mesh with the direction of its triangle added to each corner."""
    d, out = mesh.data, array("f")
    for i in range(0, len(d), 18):
        ax, ay, az = d[i + 6] - d[i], d[i + 7] - d[i + 1], d[i + 8] - d[i + 2]
        bx, by, bz = d[i + 12] - d[i], d[i + 13] - d[i + 1], d[i + 14] - d[i + 2]
        nx, ny, nz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
        size = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        normal = (nx / size, ny / size, nz / size)
        for j in (i, i + 6, i + 12):
            out.extend(d[j : j + 6])
            out.extend(normal)
    return out


@dataclass(slots=True)
class Scene:
    """Everything the view shows, ready to be sent to the graphics card."""

    box: BBox = (0, 0, 50_000_000, 40_000_000)
    thickness: float = 1.6
    faces: tuple[QImage, QImage] | None = None  # top, bottom
    board: Mesh = field(default_factory=Mesh)
    #: shape name -> its triangles
    shapes: dict[str, Mesh] = field(default_factory=dict)
    #: (component, shape name, is it a stand-in for something unknown)
    parts: list[tuple[Component, str, bool]] = field(default_factory=list)


def board_body(board: Board, thickness: float) -> Mesh:
    """The edges of the board and the walls of its holes."""
    mesh = Mesh()
    half = thickness / 2
    base = QColor(SUBSTRATE)
    edge = (base.redF() * 0.85, base.greenF() * 0.85, base.blueF() * 0.8)

    def wall(points: list[tuple[float, float]], color: tuple[float, float, float]) -> None:
        for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1], strict=True):
            mesh.quad((ax, ay, -half), (bx, by, -half), (bx, by, half), (ax, ay, half), color)

    if board.outline:
        for shape in (board.outline, *board.cutouts):
            wall([(x / 1e6, y / 1e6) for x, y in shape.points], edge)
    for hole in holes(board):
        x, y, r = hole.position[0] / 1e6, hole.position[1] / 1e6, hole.diameter / 2e6
        turns = [2 * math.pi * k / 16 for k in range(16)]
        color = (0.8, 0.68, 0.36) if hole.plated else edge
        wall([(x + r * math.cos(t), y + r * math.sin(t)) for t in turns], color)
    return mesh


def board_scene(board: Board) -> Scene:
    """The bare board; parts are added by the window that knows their models."""
    scene = Scene(thickness=board.output.thickness / 1e6)
    if board.outline:
        scene.box = bbox_of(board.outline.points)
        scene.faces = (board_image(board, Layer.TOP, scene.box), board_image(board, Layer.BOTTOM, scene.box))
    elif (box := board.bbox()) is not None:
        scene.box = box
    scene.board = board_body(board, scene.thickness)
    return scene


def part_scene(footprint: FootprintDef, mesh: Mesh) -> Scene:
    """One part on a piece of board of its own."""
    x0, y0, x1, y1 = footprint.courtyard
    rim = 1_000_000
    board = Board()
    comp = Component("part", "", "", footprint, (0, 0))
    edge = ((x0 - rim, y0 - rim), (x1 + rim, y0 - rim), (x1 + rim, y1 + rim), (x0 - rim, y1 + rim))
    board.apply({"outline": Outline(edge), comp.id: comp})
    scene = board_scene(board)
    scene.shapes = {footprint.name: mesh}
    scene.parts = [(comp, footprint.name, False)]
    return scene


class View3D(QOpenGLWidget):
    """Left button turns, right or middle button moves, the wheel zooms."""

    failed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(320, 240)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.scene = Scene()
        self.show_parts = True
        self.background = QColor("#20252d")
        self.problem = ""
        self.yaw, self.pitch, self.distance = -25.0, 50.0, 100.0
        self.target = QVector3D()
        self._last: QPointF | None = None
        self._stale = True
        self._ready = False
        self._buffers: dict[str, tuple[QOpenGLBuffer, int]] = {}
        self._textures: list[QOpenGLTexture] = []
        self._face_buffer: QOpenGLBuffer | None = None
        fmt = self.format()
        fmt.setDepthBufferSize(24)
        fmt.setSamples(4)
        self.setFormat(fmt)

    # -- camera -----------------------------------------------------------

    def set_scene(self, scene: Scene, refit: bool = False) -> None:
        self.scene, self._stale = scene, True
        if refit:
            self.look("angle")
        self.update()

    def _middle(self) -> QVector3D:
        x0, y0, x1, y1 = self.scene.box
        return QVector3D((x0 + x1) / 2e6, (y0 + y1) / 2e6, 0)

    def fit(self) -> None:
        x0, y0, x1, y1 = self.scene.box
        size = math.hypot(x1 - x0, y1 - y0) / 1e6
        ratio = min(1.0, self.width() / max(1, self.height()))
        self.distance = max(5.0, size / 2 / math.tan(math.radians(17.5)) / ratio * 1.05)
        self.target = self._middle()
        self.update()

    def look(self, where: str) -> None:
        """ "top", "bottom", "front" or "angle"."""
        self.yaw, self.pitch = {"top": (0, 90), "bottom": (180, -90), "front": (0, 8), "angle": (-25, 50)}[where]
        self.fit()

    def view_matrix(self) -> QMatrix4x4:
        m = QMatrix4x4()
        m.translate(0, 0, -self.distance)
        m.rotate(self.pitch - 90, 1, 0, 0)
        m.rotate(self.yaw, 0, 0, 1)
        m.translate(-self.target)
        return m

    def projection(self) -> QMatrix4x4:
        m = QMatrix4x4()
        m.perspective(35, self.width() / max(1, self.height()), max(0.1, self.distance / 100), self.distance * 10 + 500)
        return m

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._last = event.position()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._last = None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._last is None:
            return
        d, self._last = event.position() - self._last, event.position()
        pans = event.buttons() & (Qt.MouseButton.RightButton | Qt.MouseButton.MiddleButton)
        if pans or event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.pan(d.x(), d.y())
        else:
            self.yaw = (self.yaw + d.x() * 0.4) % 360
            self.pitch = max(-90.0, min(90.0, self.pitch + d.y() * 0.4))
        self.update()

    def pan(self, dx: float, dy: float) -> None:
        """Move the picture by screen pixels."""
        step = 2 * self.distance * math.tan(math.radians(17.5)) / max(1, self.height())
        back, _ = self.view_matrix().inverted()
        self.target -= back.mapVector(QVector3D(dx * step, -dy * step, 0))
        self.update()

    def mouseDoubleClickEvent(self, _event: QMouseEvent) -> None:
        self.fit()

    def wheelEvent(self, event: QWheelEvent) -> None:
        self.zoom(math.pow(1.0015, event.angleDelta().y()))

    def zoom(self, factor: float) -> None:
        self.distance = max(2.0, min(5000.0, self.distance / factor))
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        moves = {
            Qt.Key.Key_Left: (-10, 0),
            Qt.Key.Key_Right: (10, 0),
            Qt.Key.Key_Up: (0, 10),
            Qt.Key.Key_Down: (0, -10),
        }
        if move := moves.get(Qt.Key(event.key())):
            self.yaw += move[0]
            self.pitch = max(-90.0, min(90.0, self.pitch + move[1]))
        elif event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom(1.2)
        elif event.key() == Qt.Key.Key_Minus:
            self.zoom(1 / 1.2)
        elif event.key() == Qt.Key.Key_Home:
            self.fit()
        else:
            super().keyPressEvent(event)
            return
        self.update()

    # -- drawing ----------------------------------------------------------

    def fail(self, text: str) -> None:
        if not self.problem:
            self.problem = text
            log.warning("3D view: %s", text)
            self.failed.emit(text)

    def initializeGL(self) -> None:
        # Called again when the widget gets another context, for example when it is moved to another window.
        self._buffers, self._textures, self._face_buffer, self._stale = {}, [], None, True
        context = self.context()
        if not context or not context.isValid():
            self.fail("No OpenGL context")
            return
        self.gl = QOpenGLFunctions(context)
        self.gl.initializeOpenGLFunctions()
        self.parts_program = self._program(_VERTEX, _FRAGMENT, ("position", "color", "normal"))
        self.face_program = self._program(_FACE_VERTEX, _FACE_FRAGMENT, ("position", "spot"))
        self._ready = self.parts_program is not None and self.face_program is not None
        context.aboutToBeDestroyed.connect(self._release, Qt.ConnectionType.DirectConnection)

    def works(self) -> bool:
        return self._ready and not self.problem and not self.grabFramebuffer().isNull()

    def closing(self) -> None:
        """Free what lies on the graphics card while its context still exists."""
        if self._ready:
            self._release()

    def _program(self, vertex: str, fragment: str, names: tuple[str, ...]) -> QOpenGLShaderProgram | None:
        program = QOpenGLShaderProgram(self)
        kinds = QOpenGLShader.ShaderTypeBit
        ok = program.addShaderFromSourceCode(kinds.Vertex, vertex)
        ok = ok and program.addShaderFromSourceCode(kinds.Fragment, fragment)
        for number, name in enumerate(names):
            program.bindAttributeLocation(name, number)
        if not ok or not program.link():
            self.fail(f"The graphics driver refused a shader: {program.log().strip()}")
            return None
        return program

    def _release(self) -> None:
        self.makeCurrent()
        self._forget()
        self.doneCurrent()
        self._ready = False

    def _forget(self) -> None:
        for buffer, _ in self._buffers.values():
            buffer.destroy()
        for texture in self._textures:
            texture.destroy()
        if self._face_buffer:
            self._face_buffer.destroy()
        self._buffers, self._textures, self._face_buffer = {}, [], None

    @staticmethod
    def _buffer(data: array) -> QOpenGLBuffer:
        buffer = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        buffer.create()
        buffer.bind()
        raw = data.tobytes()
        buffer.allocate(raw, len(raw))
        buffer.release()
        return buffer

    def _upload(self) -> None:
        self._stale = False
        self._forget()
        scene = self.scene
        for name, mesh in (("", scene.board), *((f"part:{k}", m) for k, m in scene.shapes.items())):
            if len(mesh):
                data = with_normals(mesh)
                self._buffers[name] = (self._buffer(data), len(data) // 9)
        if scene.faces:
            for image in scene.faces:
                texture = QOpenGLTexture(image)
                texture.setMinificationFilter(QOpenGLTexture.Filter.LinearMipMapLinear)
                texture.setMagnificationFilter(QOpenGLTexture.Filter.Linear)
                texture.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
                texture.setMaximumAnisotropy(4)
                self._textures.append(texture)
            x0, y0, x1, y1 = (v / 1e6 for v in scene.box)
            corners = array("f")
            for z in (scene.thickness / 2, -scene.thickness / 2):
                for u, v in ((0, 0), (1, 0), (1, 1), (0, 0), (1, 1), (0, 1)):
                    corners.extend((x1 if u else x0, y1 if v else y0, z, u, 1 - v))  # pictures start at the top
            self._face_buffer = self._buffer(corners)

    def paintGL(self) -> None:
        if not self._ready:
            return
        if self._stale:
            self._upload()
        gl = self.gl
        ratio = self.devicePixelRatioF()
        gl.glViewport(0, 0, round(self.width() * ratio), round(self.height() * ratio))
        c = self.background
        gl.glClearColor(c.redF(), c.greenF(), c.blueF(), 1.0)
        gl.glEnable(GL_DEPTH_TEST)
        gl.glDepthMask(True)
        gl.glDisable(GL_BLEND)
        gl.glClear(GL_COLOR_DEPTH)
        view, projection = self.view_matrix(), self.projection()
        self._paint_faces(view, projection)
        program = self.parts_program
        assert program
        program.bind()
        program.setUniformValue(program.uniformLocation("view"), view)
        program.setUniformValue(program.uniformLocation("projection"), projection)
        self._draw("", QMatrix4x4(), QColor("white"))
        if self.show_parts:
            for comp, name, unknown in self.scene.parts:
                if not unknown:
                    self._draw(f"part:{name}", self.part_matrix(comp), QColor("white"))
            gl.glEnable(GL_BLEND)
            gl.glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
            gl.glDepthMask(False)
            for comp, name, unknown in self.scene.parts:
                if unknown:
                    self._draw(f"part:{name}", self.part_matrix(comp), QColor(235, 90, 60, 115))
            gl.glDepthMask(True)
            gl.glDisable(GL_BLEND)
        program.release()
        gl.glDisable(GL_DEPTH_TEST)

    def part_matrix(self, comp: Component) -> QMatrix4x4:
        m = QMatrix4x4()
        up = 1 if comp.side is Layer.TOP else -1
        m.translate(comp.position[0] / 1e6, comp.position[1] / 1e6, up * self.scene.thickness / 2)
        m.rotate(comp.rotation, 0, 0, 1)
        if up < 0:
            m.scale(-1, 1, -1)
        return m

    def _draw(self, name: str, matrix: QMatrix4x4, tint: QColor) -> None:
        found = self._buffers.get(name)
        program = self.parts_program
        if not found or not program:
            return
        buffer, count = found
        program.setUniformValue(program.uniformLocation("model"), matrix)
        program.setUniformValue(program.uniformLocation("tint"), tint)
        buffer.bind()
        for number in range(3):
            program.enableAttributeArray(number)
            program.setAttributeBuffer(number, GL_FLOAT, number * 12, 3, STRIDE)
        self.gl.glDrawArrays(GL_TRIANGLES, 0, count)
        for number in range(3):
            program.disableAttributeArray(number)
        buffer.release()

    def _paint_faces(self, view: QMatrix4x4, projection: QMatrix4x4) -> None:
        program = self.face_program
        if not self._face_buffer or not program:
            return
        program.bind()
        program.setUniformValue(program.uniformLocation("view"), view)
        program.setUniformValue(program.uniformLocation("projection"), projection)
        program.setUniformValue1i(program.uniformLocation("picture"), 0)
        self._face_buffer.bind()
        program.enableAttributeArray(0)
        program.enableAttributeArray(1)
        program.setAttributeBuffer(0, GL_FLOAT, 0, 3, 20)
        program.setAttributeBuffer(1, GL_FLOAT, 12, 2, 20)
        for number, texture in enumerate(self._textures):
            program.setUniformValue(program.uniformLocation("up"), QVector3D(0, 0, 1 - 2 * number))
            texture.bind(0)
            self.gl.glDrawArrays(GL_TRIANGLES, 6 * number, 6)
            texture.release()
        program.disableAttributeArray(0)
        program.disableAttributeArray(1)
        self._face_buffer.release()
        program.release()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.problem:
            p = QPainter(self)
            p.fillRect(self.rect(), self.background)
            p.end()
