"""Why an order is late, decided by fixed rules from recorded times (Document 06, Section 16.5).

Each stage of an order has an expected duration. The stage that ran over by the most is the
reason. The AI may put the result into words but never chooses it.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.modules.support.facts import Facts

Reason = Literal[
    "RESTAURANT_DELAY",
    "RIDER_UNAVAILABLE",
    "RIDER_TIMEOUT",
    "PICKUP_DELAY",
    "DELIVERY_DELAY",
    "PAYMENT_DELAY",
    "UNKNOWN",
]
Confidence = Literal["HIGH", "MEDIUM", "LOW"]

# Assumptions, in seconds: the brief sets no service levels.
EXPECTED_SECONDS: dict[Reason, int] = {
    "PAYMENT_DELAY": 5 * 60,
    "RESTAURANT_DELAY": 30 * 60,
    "RIDER_UNAVAILABLE": 2 * 60,
    "PICKUP_DELAY": 15 * 60,
    "DELIVERY_DELAY": 30 * 60,
}
OFFER_SECONDS = 30


@dataclass(frozen=True)
class Delay:
    reason: Reason
    confidence: Confidence
    summary: str
    evidence: dict[str, int | str]


def classify(facts: Facts) -> Delay:
    end = facts.delivered_at or facts.cancelled_at or facts.now

    def lasted(start: datetime | None, stop: datetime | None) -> int | None:
        """Seconds in a stage, still counting if it has not ended. None if never started."""
        return None if start is None else max(0, round(((stop or end) - start).total_seconds()))

    stages: dict[Reason, int | None] = {
        "PAYMENT_DELAY": lasted(facts.placed_at, facts.paid_at),
        "RESTAURANT_DELAY": lasted(facts.paid_at, facts.ready_at),
        "RIDER_UNAVAILABLE": lasted(facts.ready_at, facts.assigned_at),
        "PICKUP_DELAY": lasted(facts.assigned_at, facts.picked_up_at),
        "DELIVERY_DELAY": lasted(facts.picked_up_at, facts.delivered_at),
    }
    expected = dict(EXPECTED_SECONDS)
    if facts.ready_by and facts.paid_at:  # what the restaurant promised, not what is usual
        promised = (facts.ready_by - facts.paid_at).total_seconds()
        expected["RESTAURANT_DELAY"] = max(0, round(promised))
    over = {
        reason: seconds - expected[reason]
        for reason, seconds in stages.items()
        if seconds is not None and seconds > expected[reason]
    }

    searching = stages["RIDER_UNAVAILABLE"]
    if facts.offers_expired:
        # Every unanswered offer costs its full window, even if the search was quick overall.
        lost = facts.offers_expired * OFFER_SECONDS
        over["RIDER_TIMEOUT"] = max(lost, over.pop("RIDER_UNAVAILABLE", 0))
        stages["RIDER_TIMEOUT"] = searching
    elif searching and facts.search_status == "EXHAUSTED":
        over.setdefault("RIDER_UNAVAILABLE", searching)

    evidence: dict[str, int | str] = {
        "order_status": facts.status,
        "offers_sent": facts.offers_sent,
        "offers_expired": facts.offers_expired,
    }
    if not over:
        return Delay("UNKNOWN", "LOW", "Every stage so far is within its expected time.", evidence)
    ranked = sorted(over, key=lambda reason: over[reason], reverse=True)
    reason = ranked[0]
    seconds = stages[reason] or 0
    evidence |= {"stage_seconds": seconds, "seconds_over_expected": over[reason]}
    if reason in expected:
        evidence["expected_seconds"] = expected[reason]
    clear = len(ranked) == 1 or over[reason] >= 2 * over[ranked[1]]
    return Delay(reason, "HIGH" if clear else "MEDIUM", _summary(reason, seconds, facts), evidence)


def _summary(reason: Reason, seconds: int, facts: Facts) -> str:
    minutes = duration(seconds)
    match reason:
        case "PAYMENT_DELAY":
            return f"Payment took {minutes} to be confirmed."
        case "RESTAURANT_DELAY":
            return f"The restaurant took {minutes} to prepare the order."
        case "RIDER_TIMEOUT":
            count = facts.offers_expired
            offers = "1 rider offer" if count == 1 else f"{count} rider offers"
            return f"{offers} went unanswered while finding a rider."
        case "RIDER_UNAVAILABLE":
            return f"No rider was available nearby for {minutes}."
        case "PICKUP_DELAY":
            return f"The rider took {minutes} to collect the order."
        case "DELIVERY_DELAY":
            return f"The rider was on the way to the customer for {minutes}."
        case "UNKNOWN":
            return "The reason is not known."


def duration(seconds: int) -> str:
    if seconds < 60:
        return "less than a minute"
    minutes = seconds // 60
    return "1 minute" if minutes == 1 else f"{minutes} minutes"
