"""The form every answer must have, and the check that it does."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from .context import Context, Target

CONFIDENCE = ("low", "medium", "high")
ACTIONS = ("move_part", "rotate_part", "set_value", "set_trace_width")
MOST = 25  # findings or changes in one answer

_TEXT = {"type": "string"}
_TEXTS = {"type": "array", "items": _TEXT}
_NUMBER = {"type": ["number", "null"]}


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
                    "reason": _TEXT,
                }
            ),
        },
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


@dataclass(slots=True)
class Answer:
    reply: str = ""
    findings: list[Finding] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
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
    if found := problems(value, SCHEMA):
        raise BadAnswer("; ".join(found[:5]))
    findings = [_finding(raw, context) for raw in value["findings"][:MOST]]
    changes = [
        Change(
            raw["action"],
            raw["target"].strip(),
            raw["reason"].strip(),
            raw["x"],
            raw["y"],
            raw["rotation"],
            raw["width"],
            raw["value"],
        )
        for raw in value["changes"][:MOST]
    ]
    if not value["reply"].strip() and not findings and not changes:
        raise BadAnswer("it is empty")
    return Answer(value["reply"].strip(), findings, changes)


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
