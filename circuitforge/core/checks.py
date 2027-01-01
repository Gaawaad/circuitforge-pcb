"""What the electrical and the design rules check have in common."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

from .geometry import Point
from .rules import OFF, AcceptedIssue


class Severity(StrEnum):
    ERROR = "Error"
    WARNING = "Warning"
    INFO = "Info"


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    title: str
    severity: Severity
    explanation: str = ""  # why it matters and what to do about it


@dataclass(frozen=True, slots=True)
class Issue:
    severity: Severity
    code: str
    text: str
    objects: tuple[str, ...] = ()
    location: Point | None = None
    key: str = ""  # identifies the violation when it is accepted
    #: Lengths in nanometres, where the rule is about a length ...
    measured: int | None = None
    required: int | None = None
    #: ... and words where it is not.
    found: str = ""
    needed: str = ""

    def worse_than(self, measured: int | None) -> bool:
        """Whether this is farther from what is required than a length that was measured before."""
        if self.measured is None or measured is None:
            return False
        if self.required is not None and self.measured > self.required:  # something is too long
            return self.measured > measured
        return self.measured < measured


@dataclass(slots=True)
class CheckResult:
    issues: list[Issue] = field(default_factory=list)
    excluded: list[tuple[Issue, AcceptedIssue]] = field(default_factory=list)
    #: accepted violations that no longer exist
    unused: list[AcceptedIssue] = field(default_factory=list)

    def count(self, severity: Severity) -> int:
        return sum(i.severity is severity for i in self.issues)


def severity_of(rule: Rule, severities: Mapping[str, str]) -> Severity | None:
    """Severity in force for a rule, or None when it is switched off."""
    chosen = severities.get(rule.id)
    if chosen == OFF:
        return None
    return Severity(chosen) if chosen else rule.severity


def judge(
    found: Iterable[Issue],
    rules: Mapping[str, Rule],
    severities: Iterable[tuple[str, str]],
    accepted: Iterable[AcceptedIssue],
) -> CheckResult:
    """Apply the project's severities and accepted violations to what was found."""
    chosen = dict(severities)
    known = {a.key: a for a in accepted}
    result = CheckResult()
    seen: set[str] = set()
    for issue in found:
        if issue.key in seen:
            continue
        seen.add(issue.key)
        severity = severity_of(rules[issue.code], chosen)
        if severity is None:
            continue
        issue = replace(issue, severity=severity)
        entry = known.get(issue.key)
        if entry is None:
            result.issues.append(issue)
        elif issue.worse_than(entry.measured):
            text = f"{issue.text}. This was accepted, but it has become worse since"
            result.issues.append(replace(issue, text=text))
        else:
            result.excluded.append((issue, entry))
    result.unused = [a for a in known.values() if a.key not in seen]
    order = list(Severity)
    result.issues.sort(key=lambda i: order.index(i.severity))
    return result
