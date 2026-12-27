"""The read-only tools the AI may call.

They take no arguments. A toolbox belongs to one order the caller may already see, so there is
no order ID for the AI, or for text in a customer's question, to change.
"""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from app.modules.support.delays import Delay, classify
from app.modules.support.facts import Facts

MEANING = {
    "PLACED": "The order is placed and the restaurant has not accepted it yet.",
    "ACCEPTED": "The restaurant is preparing the order.",
    "READY": "The food is ready and has not been collected yet.",
    "PICKED_UP": "The rider has the food and is on the way to the customer.",
    "DELIVERED": "The order has been delivered.",
    "CANCELLED": "The order was cancelled.",
}

CANCELLED_BY = {
    "CUSTOMER": "The customer cancelled the order.",
    "RESTAURANT": "The order was cancelled by the restaurant.",
    "ADMIN": "The order was cancelled by our staff.",
    "SYSTEM": "The order was cancelled automatically because a step took too long.",
}

DESCRIPTIONS = {
    "get_order_status": "Current order and payment status. Call this for every question.",
    "get_order_timeline": "When each step of the order happened.",
    "get_rider_location": "How far the rider is from the customer and how recent that is.",
    "get_order_eta": "Estimated minutes until delivery.",
    "get_dispatch_diagnostics": "How the search for a rider is going.",
    "classify_delay": "The reason for a delay, if any. Call this when asked why it is late.",
}


class Toolbox:
    def __init__(self, facts: Facts) -> None:
        self.facts = facts
        self.delay: Delay = classify(facts)
        self.used: set[str] = set()
        self._tools: dict[str, Callable[[], dict[str, Any]]] = {
            "get_order_status": self._status,
            "get_order_timeline": self._timeline,
            "get_rider_location": self._location,
            "get_order_eta": self._eta,
            "get_dispatch_diagnostics": self._dispatch,
            "classify_delay": self._classify,
        }

    @staticmethod
    def schemas() -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name, description in DESCRIPTIONS.items()
        ]

    def call(self, name: str) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            return {"error": "There is no such tool."}
        self.used.add(name)
        return tool()

    def meaning(self) -> str:
        return CANCELLED_BY.get(self.facts.cancelled_by or "", MEANING[self.facts.status])

    def _status(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": self.facts.status,
            "meaning": self.meaning(),
            "payment_status": self.facts.payment_status,
            "rider_assigned": self.facts.rider_assigned,
        }
        if self.facts.food_minutes is not None:
            result["food_ready_in_about_minutes"] = self.facts.food_minutes
        return result

    def _timeline(self) -> dict[str, Any]:
        facts = self.facts
        steps = {
            "placed": facts.placed_at,
            "paid": facts.paid_at,
            "accepted_by_restaurant": facts.accepted_at,
            "food_ready": facts.ready_at,
            "rider_assigned": facts.assigned_at,
            "picked_up": facts.picked_up_at,
            "delivered": facts.delivered_at,
            "cancelled": facts.cancelled_at,
        }
        return {
            "minutes_ago": {
                name: max(0, int((facts.now - at).total_seconds() // 60))
                for name, at in steps.items()
                if at
            }
        }

    def _location(self) -> dict[str, Any]:
        """Distance only: exact coordinates are never sent to the AI provider."""
        facts = self.facts
        if facts.finished:
            return {"available": False, "reason": "The order is finished."}
        if not facts.rider_assigned:
            return {"available": False, "reason": "No rider is assigned yet."}
        if not facts.location_readable or facts.rider is None:
            return {"available": False, "reason": "The rider's location is not available."}
        if facts.rider_to_customer_km is None:
            return {"available": False, "reason": "The rider's location is out of date."}
        return {"available": True, "km_from_customer": facts.rider_to_customer_km}

    def _eta(self) -> dict[str, Any]:
        if self.facts.eta is None:
            return {"available": False, "reason": "No estimate is possible right now."}
        return {"available": True, "minutes": self.facts.eta.minutes, "approximate": True}

    def _dispatch(self) -> dict[str, Any]:
        return {
            "rider_assigned": self.facts.rider_assigned,
            "offers_sent": self.facts.offers_sent,
            "offers_unanswered": self.facts.offers_expired,
        }

    def _classify(self) -> dict[str, Any]:
        return {"reason": self.delay.reason, "summary": self.delay.summary}

    def evidence(self) -> list[dict[str, Any]]:
        """What the answer rests on: the results of the tools that were used."""
        facts, items = self.facts, []

        def add(source: str, value: Any, at: datetime, unit: str | None = None) -> None:
            items.append({"source": source, "value": value, "unit": unit, "observed_at": at})

        add("order_status", facts.status, facts.now)
        if "get_order_eta" in self.used and facts.eta:
            add("eta", facts.eta.minutes, facts.now, "minutes")
        if "get_rider_location" in self.used and facts.rider_to_customer_km is not None:
            add("rider_distance", facts.rider_to_customer_km, facts.now, "km")
        if "get_dispatch_diagnostics" in self.used:
            add("rider_offers_sent", facts.offers_sent, facts.now)
        if "classify_delay" in self.used:
            add("delay_reason", self.delay.reason, facts.now)
        return items
