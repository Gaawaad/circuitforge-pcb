"""Error reports of the design rules check, as a web page or a table."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from datetime import datetime
from html import escape

from .. import __version__
from .checks import CheckResult, Issue, Severity, priority_of, priority_of_issue
from .drc_rules import RULES
from .model import Board, Component
from .presets import PRESETS
from .rules import LIMIT_LABELS, NET_LIMITS, OFF
from .units import Unit, format_length


def values(issue: Issue, fmt: Callable[[int], str]) -> tuple[str, str]:
    """Measured and required value in words."""
    return (
        issue.found if issue.measured is None else fmt(issue.measured),
        issue.needed if issue.required is None else fmt(issue.required),
    )


def object_names(board: Board, issue: Issue) -> str:
    """Affected objects, by reference for parts and by id for copper."""
    names = []
    for key in issue.objects:
        obj = board.objects.get(key)
        names.append(obj.ref if isinstance(obj, Component) else key)
    return ", ".join(names)


def preset_name(board: Board) -> str:
    preset = PRESETS.get(board.rules.preset)
    if preset is None:
        return "Custom"
    return preset.name if preset.limits == board.rules.limits else f"{preset.name}, changed"


def _rows(board: Board, result: CheckResult, unit: Unit) -> list[list[str]]:
    def fmt(nm: float) -> str:
        return format_length(nm, unit)

    rows = []
    entries = [(i, i.severity.value, "") for i in sorted(result.issues, key=lambda i: priority_of_issue(i, RULES))]
    entries += [(i, "Accepted", a.reason) for i, a in result.excluded]
    for issue, state, reason in entries:
        place = f"{fmt(issue.location[0])}, {fmt(issue.location[1])}" if issue.location else ""
        measured, required = values(issue, fmt)
        rule = RULES[issue.code]
        rows.append(
            [
                state,
                rule.id,
                issue.text,
                object_names(board, issue),
                place,
                measured,
                required,
                rule.explanation,
                reason,
                priority_of(rule, issue.severity).value,
            ]
        )
    return rows


HEADERS = [
    "Severity",
    "Rule",
    "Problem",
    "Objects",
    "Location (x, y)",
    "Measured",
    "Required",
    "Explanation",
    "Reason",
    "Priority",
]


def to_csv(board: Board, result: CheckResult, unit: Unit) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADERS)
    for row in _rows(board, result, unit):
        # A leading = + or @ would be run as a formula by a spreadsheet.
        writer.writerow([f"'{c}" if c[:1] in "=+@" and c else c for c in row])
    return out.getvalue()


_STYLE = """
body { font: 15px/1.45 system-ui, "Segoe UI", sans-serif; margin: 2rem; color: #1c2128; background: #fff; }
h1 { font-size: 1.5rem; margin: 0 0 .3rem; } h2 { font-size: 1.1rem; margin: 2rem 0 .5rem; }
table { border-collapse: collapse; width: 100%; } th { text-align: left; }
th, td { padding: .4rem .6rem; border-bottom: 1px solid #d5dae1; vertical-align: top; }
.Error { color: #b3261e; font-weight: 600; } .Warning { color: #8a5a00; font-weight: 600; }
.Info, .Accepted, small { color: #5b6572; } table.limits { width: auto; }
"""


def to_html(board: Board, result: CheckResult, unit: Unit, name: str, now: datetime | None = None) -> str:
    def fmt(nm: float) -> str:
        return format_length(nm, unit)

    def row(cells: list[str], tag: str = "td") -> str:
        return "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"

    when = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    counts = [f"{result.count(s)} {s.value.lower()}{'' if s is Severity.INFO else 's'}" for s in Severity]
    counts.append(f"{len(result.excluded)} accepted")
    parts = [
        "<!DOCTYPE html>",
        f'<html lang="en"><head><meta charset="utf-8"><title>{escape(name)}: design rules check</title>',
        f"<style>{_STYLE}</style></head><body>",
        f"<h1>Design rules check: {escape(name)}</h1>",
        f"<p>{', '.join(counts)}</p>",
        f"<p><small>{when}, CircuitForge {__version__}. Limits: {escape(preset_name(board))}.</small></p>",
    ]
    rows = _rows(board, result, unit)
    if rows:
        parts += ["<h2>Problems</h2>", "<table>", row(["Severity", *HEADERS[2:7]], "th")]
        for state, rule, text, objects, place, measured, required, explanation, reason, priority in rows:
            note = f"Accepted: {reason}" if reason else explanation
            parts.append(
                row(
                    [
                        f'<span class="{state}">{state}</span><br><small>{priority}</small>',
                        f"{escape(text)}<br><small>{escape(note)} [{rule}]</small>",
                        f"<small>{escape(objects)}</small>",
                        place,
                        escape(measured),
                        escape(required),
                    ]
                )
            )
        parts.append("</table>")
    else:
        parts.append("<p>No problems were found.</p>")
    rules = board.rules
    parts += ["<h2>Limits used</h2>", '<table class="limits">']
    parts += [row([label, fmt(getattr(rules.limits, key))]) for key, label in LIMIT_LABELS.items()]
    parts.append("</table>")
    if rules.classes:
        parts += ["<h2>Net classes</h2>", '<table class="limits">']
        parts.append(row(["Class", *(LIMIT_LABELS[k] for k in NET_LIMITS), "Nets"], "th"))
        for c in rules.classes:
            limits = rules.inherited(c.id)
            nets = ", ".join(n.name for n in board.nets if n.net_class == c.id)
            parts.append(row([escape(c.name), *(fmt(getattr(limits, k)) for k in NET_LIMITS), escape(nets)]))
        parts.append("</table>")
    own = [n for n in board.nets if any(getattr(n.limits, k) is not None for k in NET_LIMITS)]
    if own:
        parts += ["<h2>Nets with limits of their own</h2>", '<table class="limits">']
        parts.append(row(["Net", *(LIMIT_LABELS[k] for k in NET_LIMITS)], "th"))
        parts += [row([escape(n.name), *(fmt(getattr(board.net_limits(n.id), k)) for k in NET_LIMITS)]) for n in own]
        parts.append("</table>")
    changed = [(RULES[k].title, v) for k, v in rules.severities if k in RULES]
    if changed:
        parts += ["<h2>Rules with a changed severity</h2>", '<table class="limits">']
        parts += [row([escape(title), "Not checked" if v == OFF else v]) for title, v in changed]
        parts.append("</table>")
    parts.append(
        "<p><small>Not checked: reference and value texts, copper heating, and signal quality.</small></p>"
        "</body></html>\n"
    )
    return "\n".join(parts)
