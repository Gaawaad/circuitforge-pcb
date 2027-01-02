"""The form every answer must have, and the check that it does."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, replace
from typing import Any

from ..core.checks import Issue
from .context import Context, Target

CONFIDENCE = ("low", "medium", "high")
ACTIONS = (
    "fix_problem",
    "route_net",
    "connect_pin",
    "disconnect_pin",
    "mark_unused",
    "add_part",
    "remove_part",
    "move_part",
    "rotate_part",
    "flip_part",
    "set_value",
    "set_footprint",
    "set_trace_width",
    "add_zone",
    "arrange_parts",
    "tidy_traces",
    "match_lengths",
    "make_pair",
    "change_zone",
    "remove_zone",
    "add_trace",
    "remove_traces",
    "set_trace_layer",
    "add_via",
    "change_via",
    "remove_vias",
    "set_copper_net",
    "remove_selected",
    "set_board_outline",
    "fit_board",
    "add_cutout",
    "remove_cutouts",
    "add_board_part",
    "set_label",
    "add_text",
    "change_text",
    "remove_text",
    "rename_part",
    "rename_net",
    "remove_net",
    "set_rules",
    "accept_problem",
    "set_properties",
    "set_project_info",
    "move_symbol",
    "rotate_symbol",
    "mirror_symbol",
    "move_to_sheet",
    "rename_sheet",
    "use_library_parts",
)
#: Other names that small models use although they are told the right one.
_VERBS = {"delete": "remove", "erase": "remove", "clear": "remove", "create": "add", "draw": "add", "edit": "change"}
_NOUNS = {"copper_zone": "zone", "copper_zones": "zone", "zones": "zone", "component": "part", "trace": "traces"}
_ACTIONS = {
    "remove_via": "remove_vias",
    "remove_cutout": "remove_cutouts",
    "add_slot": "add_cutout",
    "set_text": "change_text",
    "remove_texts": "remove_text",
    "remove_track": "remove_traces",
    "remove_tracks": "remove_traces",
    "add_traces": "add_trace",
    "set_zone": "change_zone",
    "set_via": "change_via",
    "change_vias": "change_via",
    "change_value": "set_value",
    "change_trace_width": "set_trace_width",
    "remove_parts": "remove_part",
    "remove_selection": "remove_selected",
    "use_library_part": "use_library_parts",
    "convert_parts": "use_library_parts",
    "replace_part": "use_library_parts",
    "replace_parts": "use_library_parts",
}
#: Actions about one part or pin each. A list of them in one target is taken apart.
EACH = ("remove_part", "flip_part", "rotate_part", "set_value", "set_footprint", "set_label", "set_properties")
EACH_PIN = ("disconnect_pin", "mark_unused", "connect_pin")
SELECTION = ("selected", "selection", "the selection", "selected parts", "selected objects")
MOST = 25  # findings or changes in one answer
LONGEST_NOTE = 200  # characters of a rule to remember
MOST_APART = 60  # changes after lists are taken apart

_TEXT = {"type": "string"}
_TEXTS = {"type": "array", "items": _TEXT}
_NUMBER = {"type": ["number", "null"]}
_SOME_TEXTS = {"type": ["array", "null"], "items": _TEXT}


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    # Services with a strict mode want every field to be required and no others to be allowed.
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


SCHEMA = _object(
    {
        "reply": _TEXT,
        "findings": {
            "type": "array",
            "items": _object(
                {
                    "issue_type": _TEXT,
                    "affected_objects": _TEXTS,
                    "explanation": _TEXT,
                    "possible_causes": _TEXTS,
                    "suggested_action": _TEXT,
                    "confidence": {"type": "string", "enum": list(CONFIDENCE)},
                    "required_information": _TEXTS,
                    "needs_engineer": {"type": "boolean"},
                }
            ),
        },
        "changes": {
            "type": "array",
            "items": _object(
                {
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "target": _TEXT,
                    "x": _NUMBER,
                    "y": _NUMBER,
                    "rotation": _NUMBER,
                    "width": _NUMBER,
                    "value": {"type": ["string", "null"]},
                    "net": {"type": ["string", "null"]},
                    "symbol": {"type": ["string", "null"]},
                    "connections": _SOME_TEXTS,
                    "settings": _SOME_TEXTS,
                    "points": _SOME_TEXTS,
                    "reason": _TEXT,
                }
            ),
        },
        "remember": _TEXTS,
    }
)


@dataclass(frozen=True, slots=True)
class Finding:
    issue_type: str
    objects: tuple[Target, ...]
    explanation: str
    suggested_action: str = ""
    causes: tuple[str, ...] = ()
    confidence: str = "low"
    required_information: tuple[str, ...] = ()
    needs_engineer: bool = True
    #: Names the answer used that are not in the design.
    unknown: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Change:
    """An edit the assistant proposes. It has no effect until the user approves it."""

    action: str
    target: str
    reason: str = ""
    x: float | None = None  # millimetres
    y: float | None = None
    rotation: float | None = None
    width: float | None = None  # millimetres
    value: str | None = None
    net: str | None = None
    symbol: str | None = None
    connections: tuple[str, ...] = ()  # "1=VCC"
    issue: Issue | None = None  # the reported problem that the target means
    settings: tuple[str, ...] = ()  # "clearance=0.3"
    points: tuple[str, ...] = ()  # "12.5,3" in millimetres, or a pin
    #: Ids of the objects that the target means, for things without a name of their own.
    objects: frozenset[str] = frozenset()
    on_board: bool = True  # where the problem was reported


@dataclass(slots=True)
class Answer:
    reply: str = ""
    findings: list[Finding] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    remember: tuple[str, ...] = ()  # rules that the user may want to keep
    #: False when the model wrote plain text instead of the agreed form.
    checked: bool = True


class BadAnswer(ValueError):
    """The answer does not have the agreed form; the message says where."""


def problems(value: Any, schema: dict[str, Any], where: str = "answer") -> list[str]:
    """Compare a value with the few JSON Schema keywords that :data:`SCHEMA` uses."""
    kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    if not any(_is(value, kind) for kind in kinds):
        return [f"{where} should be {' or '.join(kinds)}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{where} should be one of {', '.join(schema['enum'])}"]
    found: list[str] = []
    if isinstance(value, dict):
        known = schema["properties"]
        found += [f"{where}.{key} is missing" for key in schema["required"] if key not in value]
        found += [f"{where}.{key} is not a known field" for key in value if key not in known]
        for key, inner in known.items():
            if key in value:
                found += problems(value[key], inner, f"{where}.{key}")
    elif isinstance(value, list):
        for number, item in enumerate(value):
            found += problems(item, schema["items"], f"{where}[{number}]")
    return found


def _is(value: Any, kind: str) -> bool:
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    types = {"string": str, "array": list, "object": dict, "boolean": bool, "null": type(None)}
    return isinstance(value, types[kind])


def parse(text: str, context: Context) -> Answer:
    """Read an answer and check it. Raises :class:`BadAnswer` when it does not have the agreed form."""
    value = _json(text)
    if value is None:
        if "{" in text and '"reply"' in text:
            raise BadAnswer("it is not valid JSON")
        return Answer(text.strip(), checked=False)
    _complete(value, SCHEMA)
    tidy_changes(value)
    if found := problems(value, SCHEMA):
        raise BadAnswer("; ".join(found[:5]))
    findings = [_finding(raw, context) for raw in value["findings"][:MOST]]
    changes = read_changes(value["changes"], context)
    if not value["reply"].strip() and not findings and not changes:
        raise BadAnswer("it is empty")
    return Answer(value["reply"].strip(), findings, changes, short_rules(value["remember"]))


def tidy_changes(value: dict[str, Any]) -> None:
    for raw in value["changes"] if isinstance(value.get("changes"), list) else ():
        if isinstance(raw, dict):
            _tidy(raw)


def read_changes(raws: list[dict[str, Any]], context: Context) -> list[Change]:
    return [c for raw in raws[:MOST] for c in _changes(raw, context)][:MOST_APART]


def short_rules(values: list[str]) -> tuple[str, ...]:
    """Rules to remember, in the form in which they are kept."""
    found = (" ".join(v.split()).strip("“”\"' ") for v in values)
    return tuple(dict.fromkeys(f for f in found if f and len(f) <= LONGEST_NOTE))[:3]


def _complete(value: Any, schema: dict[str, Any]) -> None:
    """Fill in fields that may be empty. Models without a strict mode leave them out."""
    if isinstance(value, dict) and "properties" in schema:
        for key, inner in schema["properties"].items():
            if key not in value and "null" in inner["type"]:
                value[key] = None
            elif key not in value and inner["type"] == "array":
                value[key] = []
            _complete(value.get(key), inner)
    elif isinstance(value, list) and "items" in schema:
        for item in value:
            _complete(item, schema["items"])


def _tidy(raw: dict[str, Any]) -> None:
    """Put right what is plainly meant: other names for an action, numbers as text, one text instead of a list."""
    if isinstance(action := raw.get("action"), str) and action not in ACTIONS:
        name = re.sub(r"[\s-]+", "_", action.strip().casefold())
        verb, _, noun = name.partition("_")
        name = f"{_VERBS.get(verb, verb)}_{_NOUNS.get(noun, noun)}"
        raw["action"] = found if (found := _ACTIONS.get(name, name)) in ACTIONS else action
    if isinstance(raw.get("target"), list) and all(isinstance(t, str) for t in raw["target"]):
        raw["target"] = ", ".join(raw["target"])
    for key in ("target", "reason"):
        if raw.get(key) is None:
            raw[key] = ""
    for key in ("x", "y", "rotation", "width"):
        if isinstance(value := raw.get(key), str):
            number = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*(?:mm|°|deg|degrees)?\s*", value)
            raw[key] = float(number[1]) if number else None if not value.strip() else value
    for key in ("connections", "settings", "points"):
        value = raw.get(key)
        if isinstance(value, str):
            raw[key] = [value] if value.strip() else []
        elif isinstance(value, dict):
            raw[key] = [f"{k}={v}" for k, v in value.items()]
        elif isinstance(value, list) and key == "points":
            raw[key] = [
                f"{p[0]},{p[1]}" if isinstance(p, list) and len(p) == 2 and all(_is(v, "number") for v in p) else p
                for p in value
            ]


def _changes(raw: dict[str, Any], context: Context) -> list[Change]:
    """The change, or one for each of the parts or pins in its target."""
    found, target = _change(raw, context), raw["target"].strip()
    if raw["action"] not in EACH + EACH_PIN:
        return [found]
    if target.casefold() in SELECTION:
        names = context.selected_parts if raw["action"] in EACH else []
    else:
        names = [t for t in re.split(r"\s*[,;]\s*|\s+and\s+", target) if t]
    return [replace(found, target=name) for name in names] or [found]


def _change(raw: dict[str, Any], context: Context) -> Change:
    target = raw["target"].strip()
    meant = context.find(target)
    issue = meant.issue if meant and raw["action"] in ("fix_problem", "accept_problem") else None
    return Change(
        raw["action"],
        target,
        raw["reason"].strip(),
        raw["x"],
        raw["y"],
        raw["rotation"],
        raw["width"],
        raw["value"],
        raw["net"],
        raw["symbol"],
        tuple(c.strip() for c in raw["connections"] or () if c.strip()),
        issue,
        _texts(raw["settings"] or []),
        _texts(raw["points"] or []),
        context.objects(target),
        meant.on_board if meant else True,
    )


def _json(text: str) -> Any:
    """The JSON object in the text, which some models wrap in a code block or a sentence."""
    text = text.strip()
    for candidate in (text, text[text.find("{") : text.rfind("}") + 1]):
        try:
            value = json.loads(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _finding(raw: dict[str, Any], context: Context) -> Finding:
    known: list[Target] = []
    unknown: list[str] = []
    for name in raw["affected_objects"]:
        target = context.find(name)
        if target is None:
            if not context.is_general(name):
                unknown.append(name.strip())
        elif target not in known:
            known.append(target)
    return Finding(
        raw["issue_type"].strip() or "Remark",
        tuple(known),
        raw["explanation"].strip(),
        raw["suggested_action"].strip(),
        _texts(raw["possible_causes"]),
        raw["confidence"],
        _texts(raw["required_information"]),
        raw["needs_engineer"],
        tuple(u for u in unknown if u),
    )


def _texts(values: list[str]) -> tuple[str, ...]:
    return tuple(v.strip() for v in values if v.strip())
