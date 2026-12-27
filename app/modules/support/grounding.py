"""Rejects AI answers that say something the tools did not (Document 06, Section 16.7).

It errs on the side of rejecting: the customer then gets the plain answer, which is correct.
"""

import json
import re

from app.modules.support.tools import Toolbox

# Wording that claims a stage has been reached.
_DONE = r"(?:is|was|has been|have been|been|'s been|got|already|successfully|just)\s+(?:\w+ly\s+)?"
_CLAIMS = {
    "DELIVERED": rf"{_DONE}delivered|has arrived|was dropped off|been dropped off",
    "CANCELLED": rf"{_DONE}cancell?ed",
    "PICKED_UP": (
        rf"{_DONE}(?:picked up|collected)|has picked up|picked up your|has collected"
        r"|out for delivery|(?:on (?:its|the|their|his|her) way|heading|en route) to you"
        r"|(?:has|have) your (?:food|order)"
    ),
    "READY": r"(?:food|order|it) (?:is|'s) (?:now )?ready",
    "ACCEPTED": (
        r"(?:being|currently|is|'s|are|still) prepar(?:ed|ing)|being (?:cooked|made)"
        r"|restaurant has accepted"
    ),
}
_NAMES = r"\b(PLACED|ACCEPTED|READY|PICKED_UP|DELIVERED|CANCELLED)\b"
# "has not been delivered", "once it is picked up", "will let you know when it's ready"
_NOT_A_CLAIM = re.compile(
    r"(?:n't|\b(?:not|never|no|once|when|until|after|before|if|will|yet to|waiting|whether))"
    r"\b[^.!?]*$",
    re.IGNORECASE,
)
_SMALL_NUMBERS = (
    "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty"
)
_WORDS = {word: str(number) for number, word in enumerate(_SMALL_NUMBERS.split(" "), start=2)}
_WORDS |= {"thirty": "30", "forty": "40", "fifty": "50", "sixty": "60"}
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_MINUTES = re.compile(r"(\d+(?:\.\d+)?)[ -]*(?:more )?min(?:ute)?s?\b(?! ago)")
_ARRIVAL = re.compile(
    r"\b(?:arriv\w*|away|deliver\w*|reach\w*|there|with you|estimat\w*|eta|expect\w*|in)\b"
)

_COOKING = re.compile(r"\b(?:ready|prepar\w*|cook\w*|kitchen)\b")
_TO_YOU = re.compile(r"\b(?:arriv\w*|deliver\w*|reach\w*|there|with you|to you|eta)\b")


def problem(answer: str, toolbox: Toolbox) -> str | None:
    """Why the answer cannot be trusted, or None if it can."""
    if not toolbox.used:
        return "no_tool_used"
    text = answer.replace("\u2019", "'")
    status = toolbox.facts.status
    if any(name != status for name in re.findall(_NAMES, text)):
        return "wrong_status"
    for claimed, pattern in _CLAIMS.items():
        if claimed == status:
            continue
        for match in re.finditer(pattern, text, re.IGNORECASE):
            if _is_past(claimed, status) or _NOT_A_CLAIM.search(text[: match.start()]):
                continue
            return "wrong_status"

    results = json.dumps([toolbox.call(name) for name in sorted(toolbox.used)])
    known = {float(n) for n in _NUMBER.findall(results)}
    text = re.sub(r"[a-z]+", lambda word: _WORDS.get(word[0], word[0]), text.lower())
    if any(float(n) not in known for n in _NUMBER.findall(text)):
        return "unknown_number"
    # An arrival time must be the estimate, not a number that happens to be in the timeline.
    eta = toolbox.facts.eta.minutes if toolbox.facts.eta else None
    for sentence in re.split(r"[.!?;](?:\s|$)", text):
        # The restaurant's promise is about the food, and must be worded that way.
        cooking = _COOKING.search(sentence) and not _TO_YOU.search(sentence)
        right = toolbox.facts.food_minutes if cooking else eta
        if _ARRIVAL.search(sentence) and any(float(n) != right for n in _MINUTES.findall(sentence)):
            return "wrong_estimate"
    return None


def _is_past(claimed: str, status: str) -> bool:
    """A delivered order was also picked up, so saying that is true as well."""
    order = ("ACCEPTED", "READY", "PICKED_UP", "DELIVERED")
    if claimed == "ACCEPTED" or claimed not in order or status not in order:
        return False
    return order.index(claimed) < order.index(status)
