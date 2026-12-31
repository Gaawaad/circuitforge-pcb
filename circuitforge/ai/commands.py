"""Reads what a user types: plain orders that need no model, and whether something is to be done at all."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from ..core.model import Board
from .answers import Change

_POLITE = r"(?:please|can you|could you|would you|will you|i want you to|i need you to|you should|now|just|and|then|ok|hi|hello)"
_DO = (
    r"remove|delete|erase|clear|get rid of|add|place|put|insert|create|make|draw|move|shift|rotate|turn|flip|mirror|"
    r"change|set|edit|increase|decrease|reduce|widen|narrow|enlarge|resize|rename|renumber|number|connect|disconnect|"
    r"wire|join|route|unroute|reroute|fill|pour|replace|swap|assign|arrange|tidy|clean|mark|accept|apply|solve|fix|"
    r"repair|correct|fit|shrink|trim"
)
_KINDS = {"zone": "zone", "pour": "zone", "plane": "zone", "trace": "traces", "track": "traces", "via": "vias"}
_FILLERS = {
    *("a", "an", "the", "that", "which", "who", "is", "are", "on", "of", "from", "in", "to", "for", "with", "net"),
    *("layer", "side", "copper", "any", "it", "nets", "connected", "belong", "belongs", "have", "has", "my", "pcb"),
    *("board", "please", "this", "assigned", "all"),
}
_NOT = {"not", "without", "except", "isn't", "isnt", "aren't", "arent", "no"}
_LOOSE = {"unconnected", "floating", "disconnected", "netless"}


def asks_for_edit(text: str) -> bool:
    """Whether a message tells the program to do something, instead of asking about it."""
    return bool(re.match(rf"^\W*(?:{_POLITE}\W+)*(?:{_DO})\b", text.casefold()))


_CHECKED = (
    r"simulat\w*|calculat\w*|step by step|in steps|make sure|so that|until|and (?:then|check|verify|test|compare)|"
    r"then (?:check|verify|test|route|simulate)"
)
_GOALS = (
    r"design|optimi[sz]e|improve|tune|find|work out|work through|dimension|size|choose|check|verify|finish|complete"
)


def wants_steps(text: str) -> bool:
    """Whether a message is a task whose result has to be tried or calculated, so that one answer is not enough."""
    low = text.casefold()
    task = asks_for_edit(text) or re.match(rf"^\W*(?:{_POLITE}\W+)*(?:{_GOALS})\b", low)
    return bool(task and re.search(rf"\b(?:{_CHECKED})\b", low))


def read_note(text: str) -> str:
    """The rule in a message such as "Remember: use 0805 resistors", or nothing.

    Messages that only might be meant this way go to the model, which can suggest a rule.
    """
    said = " ".join(text.split())
    if said.endswith("?") or len(said) > 200:
        return ""
    please = r"^(?:please\W+)?"
    if found := re.match(rf"{please}remember(?:\s+(?:that|to|this)\b\s*:?|\s*:)\s*(.+)$", said, re.I):
        note = found[1]
    elif re.match(rf"{please}(?:from now on|in (?:the )?future|always|never(?! mind))\b.+", said, re.I):
        note = re.sub(please, "", said, count=1, flags=re.I)
    else:
        return ""
    return note[0].upper() + note[1:]


def read_order(text: str, board: Board) -> Change | None:
    """An order to remove copper that leaves nothing to guess, such as "remove the zones not connected to GND".

    Everything else is left to the model, also a sentence with a single word that is not understood.
    """
    low = " ".join(text.casefold().split()).rstrip(".! ")
    found = re.fullmatch(
        rf"(?:{_POLITE}\W+)*(?:remove|delete|erase|clear|get rid of) (?P<before>(?:[\w'()+/.-]+ )*?)"
        r"(?P<kind>zone|pour|plane|trace|track|via)(?P<many>s?)(?P<after>(?: [\w'()+/.-]+)*)",
        low,
    )
    if not found:
        return None
    nets = {n.name.casefold(): n.name for n in board.nets}
    layers, named, negative, loose = set(), [], False, False
    before, after = found["before"].split(), found["after"].split()
    words = [*before, *after]
    for number, word in enumerate(words):
        following = words[number + 1] if number + 1 < len(words) else ""
        if word in nets and not (word in _FILLERS or word in _NOT):
            named.append(nets[word])
        elif word in ("top", "bottom"):
            layers.add(word)
        elif word in _NOT:
            negative = True
        elif word in _LOOSE:
            loose = True
        elif word in _FILLERS or (following in nets and _is_the(word)):
            continue
        else:
            return None
    kind = _KINDS[found["kind"]]
    if len(named) > 1 or len(layers) > 1 or (loose and (negative or named)):
        return None
    if negative and not named:  # "with no net" and "not connected"
        loose = True
    if (loose or negative) and kind != "zone":  # may also mean loose ends
        return None
    if loose:
        target = "no net"
    elif named:
        target = f"not {named[0]}" if negative else named[0]
    elif "all" in before:
        target = "all"
    elif not found["many"]:
        target = ""  # fine when there is only one
    else:
        return None
    if kind == "traces" and not target:
        return None
    return Change(f"remove_{kind}", target, value=layers.pop() if layers else None)


def _is_the(word: str) -> bool:
    """A mistyped "the", as in "connected to thr gnd"."""
    return len(word) == 3 and SequenceMatcher(None, word, "the").ratio() > 0.6
