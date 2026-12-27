import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.modules.locations.store import LastPosition
from app.modules.support.delays import classify
from app.modules.support.facts import Facts
from app.modules.support.grounding import problem
from app.modules.support.provider import Provider, ProviderError
from app.modules.support.tools import DESCRIPTIONS, Toolbox
from app.modules.tracking.eta import Estimate

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


def facts(**changes: Any) -> Facts:
    values: dict[str, Any] = {
        "order_id": uuid.uuid4(),
        "status": "PLACED",
        "payment_status": "SUCCEEDED",
        "now": NOW,
        "placed_at": ago(1),
        "offers_sent": 0,
        "offers_expired": 0,
        "location_readable": True,
    }
    names = (
        "paid_at accepted_at ready_at assigned_at picked_up_at delivered_at cancelled_at "
        "search_status rider rider_to_customer_km eta"
    )
    optional = dict.fromkeys(names.split(" "))
    return Facts(**(optional | values | changes))


def on_the_way(**changes: Any) -> Facts:
    values: dict[str, Any] = {
        "status": "PICKED_UP",
        "placed_at": ago(30),
        "paid_at": ago(29),
        "accepted_at": ago(28),
        "ready_at": ago(15),
        "assigned_at": ago(14.5),
        "picked_up_at": ago(5),
        "rider": LastPosition(17.39, 78.49, 0, is_stale=False, low_accuracy=False),
        "rider_to_customer_km": 2.2,
        "eta": Estimate(seconds=520, minutes=9, phase="TO_CUSTOMER"),
    }
    return facts(**(values | changes))


# Delay reasons


@pytest.mark.parametrize(
    ("changes", "reason", "confidence"),
    [
        ({"placed_at": ago(20)}, "PAYMENT_DELAY", "HIGH"),
        ({"placed_at": ago(61), "paid_at": ago(60)}, "RESTAURANT_DELAY", "HIGH"),
        (
            {"paid_at": ago(30), "ready_at": ago(6), "search_status": "EXHAUSTED"},
            "RIDER_UNAVAILABLE",
            "HIGH",
        ),
        ({"paid_at": ago(30), "ready_at": ago(2), "offers_expired": 3}, "RIDER_TIMEOUT", "HIGH"),
        ({"paid_at": ago(50), "ready_at": ago(41), "assigned_at": ago(40)}, "PICKUP_DELAY", "HIGH"),
        (
            {
                "paid_at": ago(90),
                "ready_at": ago(71),
                "assigned_at": ago(70),
                "picked_up_at": ago(60),
            },
            "DELIVERY_DELAY",
            "HIGH",
        ),
        ({"paid_at": ago(1)}, "UNKNOWN", "LOW"),
        # Two stages ran over by similar amounts.
        (
            {"placed_at": ago(95), "paid_at": ago(80), "ready_at": ago(38), "assigned_at": ago(37)},
            "PICKUP_DELAY",
            "MEDIUM",
        ),
        # Finished stages stop counting, and so does a cancelled order.
        (
            {"placed_at": ago(300), "paid_at": ago(299), "cancelled_at": ago(290)},
            "UNKNOWN",
            "LOW",
        ),
    ],
)
def test_delay_reasons(changes: dict[str, Any], reason: str, confidence: str) -> None:
    delay = classify(facts(**({"placed_at": ago(1)} | changes)))
    assert (delay.reason, delay.confidence) == (reason, confidence), delay


def test_a_long_kitchen_delay_outweighs_one_ignored_offer() -> None:
    delay = classify(
        facts(placed_at=ago(70), paid_at=ago(69), ready_at=ago(1), offers_expired=1, offers_sent=2)
    )
    assert delay.reason == "RESTAURANT_DELAY"
    assert delay.evidence["offers_expired"] == 1


# Checking the AI's wording


def check(answer: str, current: Facts, *used: str) -> str | None:
    toolbox = Toolbox(current)
    for name in used or DESCRIPTIONS:
        toolbox.call(name)
    return problem(answer, toolbox)


@pytest.mark.parametrize(
    "answer",
    [
        "Your order has been picked up and is about 9 minutes away.",
        "Your rider has picked up your food and is 2.2 km from you.",
        "It's on its way to you! It should arrive in approximately nine minutes.",
        "Your order hasn’t been delivered yet; the rider is on the way to you.",
        "It has not been delivered yet. It will be delivered in about 9 minutes.",
        "We'll let you know once it has been delivered. The rider has your order.",
        "The status is PICKED_UP.",
        "It was picked up 5 minutes ago and should arrive in about 9 minutes.",
        "No, it isn't cancelled. The rider has your food.",
        "The order was placed 30 minutes ago and every stage is on time.",
    ],
)
def test_true_answers_pass(answer: str) -> None:
    assert check(answer, on_the_way()) is None


@pytest.mark.parametrize(
    ("answer", "fault"),
    [
        ("Your order has been delivered. Enjoy!", "wrong_status"),
        ("Good news, it was already delivered.", "wrong_status"),
        ("Unfortunately your order was canceled.", "wrong_status"),
        ("The restaurant is still preparing your food.", "wrong_status"),
        ("Status: DELIVERED", "wrong_status"),
        ("Not to worry! Your order has been delivered.", "wrong_status"),
        ("Your order will arrive in 7 minutes.", "unknown_number"),
        # 5 and 30 are in the timeline, but they are not the estimate.
        ("Your order will arrive in 5 minutes.", "wrong_estimate"),
        ("The rider is about 30 minutes away.", "wrong_estimate"),
        ("Your order will arrive in five minutes.", "wrong_estimate"),
        ("The rider is 1.4 km away.", "unknown_number"),
    ],
)
def test_invented_answers_are_rejected(answer: str, fault: str) -> None:
    assert check(answer, on_the_way()) == fault


def test_early_claims_are_rejected() -> None:
    waiting = facts(status="READY", ready_at=ago(1), paid_at=ago(10))
    assert check("Your rider is heading to you now.", waiting) == "wrong_status"
    assert check("The food is ready and we are finding a rider.", waiting) is None


def test_an_answer_without_tools_is_rejected() -> None:
    assert problem("Your order has been picked up.", Toolbox(on_the_way())) == "no_tool_used"


def test_numbers_must_come_from_tools_that_were_called() -> None:
    assert check("About 9 minutes.", on_the_way(), "get_order_status") == "unknown_number"


# Talking to the provider


def provider(*replies: httpx.Response | Exception) -> tuple[Provider, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        reply = replies[min(len(requests), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return Provider(client, "https://ai.test/chat", "some-model", "secret-key"), requests


def says(**message: Any) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant"} | message}]})


def calls(*names: str) -> httpx.Response:
    return says(
        tool_calls=[
            {
                "id": f"call_{name}",
                "type": "function",
                "function": {"name": name, "arguments": '{"order_id": "someone-elses"}'},
                "extra_content": {"google": {"thought_signature": "sig"}},
            }
            for name in names
        ]
    )


def test_tool_results_are_sent_back() -> None:
    toolbox = Toolbox(on_the_way())
    ai, requests = provider(calls("get_order_status", "drop_table"), says(content=" Hello. "))
    assert asyncio.run(ai.answer("Where is it?", toolbox)) == "Hello."
    assert requests[0].headers["authorization"] == "Bearer secret-key"
    first, second = (json.loads(r.content) for r in requests)
    assert first["model"] == "some-model"
    assert {t["function"]["name"] for t in first["tools"]} == set(DESCRIPTIONS)
    asked, status, unknown = second["messages"][2:]
    # Gemini refuses the next request if its signature is missing.
    assert asked["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "sig"
    assert json.loads(status["content"])["status"] == "PICKED_UP"
    assert "error" in json.loads(unknown["content"])
    assert toolbox.used == {"get_order_status"}


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(429, json={"error": "quota"}),
        httpx.Response(500),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"choices": []}),
        says(content=""),
        httpx.ConnectError("no route"),
        calls("get_order_status"),  # for ever
    ],
)
def test_provider_failures_are_one_kind_of_error(reply: httpx.Response | Exception) -> None:
    ai, requests = provider(reply)
    with pytest.raises(ProviderError) as error:
        asyncio.run(ai.answer("Where is it?", Toolbox(on_the_way())))
    assert "secret-key" not in str(error.value)
    assert len(requests) <= 3


def test_nothing_private_is_sent() -> None:
    toolbox = Toolbox(on_the_way())
    ai, requests = provider(calls(*DESCRIPTIONS), says(content="ok"))
    asyncio.run(ai.answer("Where is it?", toolbox))
    sent = b"".join(r.content for r in requests).decode()
    assert str(toolbox.facts.order_id) not in sent
    for word in ('"lat"', '"lng"', "address", "email", "rider_id"):
        assert word not in sent


def test_a_promised_time_decides_when_the_kitchen_is_late() -> None:
    cooking = {"status": "ACCEPTED", "paid_at": ago(20), "accepted_at": ago(19)}
    assert classify(facts(**cooking, ready_by=NOW + timedelta(minutes=5))).reason == "UNKNOWN"
    late = classify(facts(**cooking, ready_by=ago(8)))
    assert (late.reason, late.evidence["expected_seconds"]) == ("RESTAURANT_DELAY", 720)
    long_promise = {**cooking, "paid_at": ago(50), "accepted_at": ago(49)}
    assert classify(facts(**long_promise, ready_by=NOW + timedelta(minutes=9))).reason == "UNKNOWN"


@pytest.mark.parametrize(
    ("answer", "fault"),
    [
        ("Your food should be ready in about 12 minutes.", None),
        ("The kitchen expects to finish cooking in 12 minutes.", None),
        ("Your food will be ready in 5 minutes.", "unknown_number"),
        ("Your order will arrive in 12 minutes.", "wrong_estimate"),
        ("Your food will be ready and delivered to you in 12 minutes.", "wrong_estimate"),
    ],
)
def test_a_time_for_the_food_is_not_an_arrival_time(answer: str, fault: str | None) -> None:
    box = Toolbox(facts(status="ACCEPTED", paid_at=ago(5), ready_by=NOW + timedelta(minutes=12)))
    box.call("get_order_status")
    assert problem(answer, box) == fault


def test_who_cancelled_is_said() -> None:
    for who, words in (("RESTAURANT", "by the restaurant"), ("SYSTEM", "automatically")):
        assert words in Toolbox(facts(status="CANCELLED", cancelled_by=who)).meaning()
    assert Toolbox(facts(status="CANCELLED")).meaning() == "The order was cancelled."
