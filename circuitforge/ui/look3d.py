"""How the 3D view looks: what can be switched on and off, and the shaders that do it."""

from __future__ import annotations

from dataclasses import dataclass, fields

from PySide6.QtCore import QSettings

#: name -> (label, colour at the top, colour at the bottom). None follows the theme.
BACKGROUNDS: dict[str, tuple[str, str | None, str | None]] = {
    "theme": ("As the theme", None, None),
    "studio": ("Light studio", "#f4f6f8", "#b9c1ca"),
    "sky": ("Blue", "#cfd9f2", "#6c7fa8"),
    "night": ("Dark studio", "#4a5059", "#14171b"),
    "white": ("White", "#ffffff", "#ffffff"),
}


@dataclass(frozen=True, slots=True)
class Look:
    """Everything but the background belongs to the realistic view. The fast one has none of it."""

    realistic: bool = False
    materials: bool = True
    shadows: bool = True
    reflections: bool = True
    smooth: bool = True
    background: str = "theme"

    @property
    def shows_metal(self) -> bool:
        return self.realistic and self.materials

    @property
    def casts(self) -> bool:
        return self.realistic and self.shadows

    @property
    def rounds(self) -> bool:
        return self.realistic and self.smooth


def saved_look(settings: QSettings, realistic: bool) -> Look:
    """The look of the last time. ``realistic`` is for a computer where nothing was chosen yet."""
    usual = Look(realistic)
    values = {}
    for f in fields(Look):
        default = getattr(usual, f.name)
        values[f.name] = settings.value(f"view3d/look/{f.name}", default, type=type(default))
    if values["background"] not in BACKGROUNDS:
        values["background"] = "theme"
    return Look(**values)


def save_look(settings: QSettings, look: Look) -> None:
    for f in fields(Look):
        settings.setValue(f"view3d/look/{f.name}", getattr(look, f.name))


#: A lamp above the board, slightly to its left and behind it. The shadows fall away from it.
LAMP = (-0.42, 0.5, 1.0)

_HEAD = """
#ifdef GL_ES
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
#endif
"""

# A room with a bright ceiling, a large lamp and a window, as seen by the viewer. Colours are linear in here.
_ROOM = (
    _HEAD
    + """
uniform vec3 sun; uniform float mirror;
vec3 linear(vec3 c) { return pow(max(c, vec3(0.0)), vec3(2.2)); }
vec3 shown(vec3 c) { c = c / (1.0 + 0.18 * c); return pow(c, vec3(1.0 / 2.2)); }
vec3 room(vec3 d) {
    vec3 c = mix(vec3(0.16, 0.16, 0.17), vec3(0.86, 0.9, 0.96), smoothstep(-0.7, 0.8, d.y));
    c += vec3(0.34) * max(d.z, 0.0);
    c += vec3(1.0, 0.97, 0.9) * smoothstep(0.84, 0.97, dot(d, normalize(vec3(0.3, 0.75, 0.55))));
    c += vec3(0.5, 0.55, 0.62) * smoothstep(0.90, 0.99, dot(d, normalize(vec3(-0.75, 0.2, 0.6))));
    return c;
}
vec3 lit(vec3 base, vec3 n, vec3 eye, float metal, float gloss, float shade) {
    vec3 away = reflect(-eye, n);
    float side = max(dot(n, sun), 0.0);
    float sky = 0.5 + 0.5 * n.y;
    vec3 flat_ = base * (0.34 + 0.20 * sky + 0.72 * side) * shade;
    float edge = pow(1.0 - max(dot(n, eye), 0.0), 5.0);
    float lamp = pow(max(dot(n, normalize(eye + sun)), 0.0), mix(18.0, 90.0, gloss));
    vec3 seen = mix(vec3(0.75), room(away), mirror);
    vec3 plastic = flat_ + seen * (0.022 + 0.45 * edge) * gloss * mix(0.5, 1.0, mirror) * shade
        + vec3(mix(0.05, 0.28, gloss) * lamp * shade);
    vec3 steel = base * (seen * 0.85 + 0.2 * side + 0.5 * lamp) * mix(1.0, shade, 0.7);
    return mix(plastic, steel, metal);
}"""
)

PART_VERTEX = """
attribute highp vec3 position; attribute mediump vec3 color; attribute mediump vec3 normal; attribute mediump float stuff;
uniform highp mat4 model; uniform highp mat4 view; uniform highp mat4 projection;
varying mediump vec3 tone; varying mediump vec3 facing; varying highp vec3 place; varying mediump float metal;
void main() {
    highp vec4 at = view * model * vec4(position, 1.0);
    tone = color; place = at.xyz; facing = (view * model * vec4(normal, 0.0)).xyz; metal = stuff;
    gl_Position = projection * at;
}"""
PART_FRAGMENT = (
    _ROOM
    + """
varying mediump vec3 tone; varying mediump vec3 facing; varying highp vec3 place; varying mediump float metal;
uniform vec4 tint; uniform vec4 glow; uniform float solid; uniform float shiny;
void main() {
    vec3 n = normalize(facing); vec3 eye = normalize(-place);
    if (dot(n, eye) < 0.0) n = -n;
    vec3 base = mix(mix(tone, tint.rgb, tint.a < 1.0 ? 1.0 : 0.0), glow.rgb, glow.a);
    float steel = metal * shiny * (1.0 - glow.a);
    gl_FragColor = vec4(shown(lit(linear(base), n, eye, steel, 0.35, 1.0)), tint.a * solid);
}"""
)
FACE_VERTEX = """
attribute highp vec3 position; attribute highp vec2 spot;
uniform highp mat4 view; uniform highp mat4 projection; uniform highp vec3 up;
varying highp vec2 uv; varying mediump vec3 facing; varying highp vec3 place;
void main() {
    highp vec4 at = view * vec4(position, 1.0);
    uv = spot; place = at.xyz; facing = (view * vec4(up, 0.0)).xyz;
    gl_Position = projection * at;
}"""
FACE_FRAGMENT = (
    _ROOM
    + """
varying highp vec2 uv; varying mediump vec3 facing; varying highp vec3 place;
uniform sampler2D picture; uniform sampler2D bare; uniform sampler2D dark; uniform float shiny; uniform float casts;
void main() {
    vec4 c = texture2D(picture, uv);
    if (c.a < 0.5) discard;
    vec3 n = normalize(facing); vec3 eye = normalize(-place);
    if (dot(n, eye) < 0.0) n = -n;
    vec4 below = texture2D(dark, vec2(uv.x, 1.0 - uv.y));
    float shade = 1.0 - casts * (0.62 * below.r + 0.45 * below.g * (1.0 - 0.6 * below.r));
    float metal = shiny * texture2D(bare, uv).r;
    gl_FragColor = vec4(shown(lit(linear(c.rgb / c.a), n, eye, metal, mix(0.35, 1.0, shiny), shade)), 1.0);
}"""
)

#: Shadows are painted on a picture of the board: red falls away from the lamp, green is close to what stands there.
CAST_VERTEX = """
attribute highp vec3 position; uniform highp mat4 model; uniform highp mat4 onto;
void main() { gl_Position = onto * model * vec4(position, 1.0); }"""
CAST_FRAGMENT = _HEAD + "void main() { gl_FragColor = vec4(1.0); }"
SCREEN_VERTEX = """
attribute highp vec2 corner; varying highp vec2 uv;
void main() { uv = corner * 0.5 + 0.5; gl_Position = vec4(corner, 0.0, 1.0); }"""
BLUR_FRAGMENT = (
    _HEAD
    + """
varying highp vec2 uv; uniform sampler2D picture; uniform highp vec2 near; uniform highp vec2 wide;
void main() {
    float a = 0.0; float b = 0.0; float all = 0.0;
    for (int i = -6; i <= 6; i++) {
        float k = float(i); float w = exp(-k * k / 12.0);
        a += w * texture2D(picture, uv + near * k).r; b += w * texture2D(picture, uv + wide * k).g; all += w;
    }
    gl_FragColor = vec4(a / all, b / all, 0.0, 1.0);
}"""
)
BACK_FRAGMENT = (
    _HEAD
    + """
varying highp vec2 uv; uniform vec4 top; uniform vec4 bottom;
void main() { gl_FragColor = vec4(mix(bottom.rgb, top.rgb, uv.y), 1.0); }"""
)
