"""A busy few minutes in one city, played through the public API only.

python scripts/simulator.py                      200 orders, 100 moving riders
python scripts/simulator.py --profile stress     300 orders in 2 minutes, every accept sent twice
python scripts/simulator.py --profile one-account   the same through one customer account

Riders really move: they ride to the restaurant, then to the customer, and send a ping every five
seconds. The script then judges the run from the answers it got and exits with 1 if anything was
wrong. The server needs ENABLE_EVAL_ENDPOINTS=true, and keeps the test accounts and orders, so use
a separate database if yours matters. No token or secret is ever printed.
"""

import argparse
import asyncio
import hashlib
import hmac
import json
import math
import os
import random
import sys
import time
from collections import Counter, defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

NEAR = {"lat": 17.385, "lng": 78.4867}
METRES = 111_320  # in one degree of latitude
TEST_SECRET = "whsec_aiopen_r2_test"  # published in the brief; override by environment variable
Actor = dict[str, Any]
Place = tuple[float, float]

# ignore: share of offers a rider lets expire. silent: share of riders who vanish halfway.
PROFILES: dict[str, dict[str, Any]] = {
    "mixed": {"orders": 200, "customers": 200, "ignore": 0.1, "silent": 0.05, "taps": 1},
    "stress": {"orders": 300, "customers": 300, "ignore": 0.0, "silent": 0.0, "taps": 2},
    # Everything through one customer and one restaurant, who look at every order once a second.
    "one-account": {
        "orders": 300,
        "customers": 1,
        "restaurants": 1,
        "ignore": 0.0,
        "silent": 0.0,
        "taps": 2,
        "look": 1.0,
    },
}


@dataclass
class Sale:
    """One order, as seen from outside."""

    id: str
    customer: Actor
    ready: float = 0
    offered: float | None = None
    # assignment ID -> (rider ID, when the rider was told, when the rider reported delivery)
    assignments: dict[str, tuple[str, float, float | None]] = field(default_factory=dict)
    final: dict[str, Any] = field(default_factory=dict)


@dataclass
class Run:
    capacity: int
    wanted: int
    sales: dict[str, Sale] = field(default_factory=dict)
    answers: Counter[tuple[str, int]] = field(default_factory=Counter)
    latency: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    failures: list[str] = field(default_factory=list)
    streams: list[Counter[str]] = field(default_factory=list)
    ping_to_customer: list[float] = field(default_factory=list)
    ignored: int = 0
    silent: int = 0

    def most_held(self) -> int:
        """Most orders one rider held at once. Counted from when the rider heard of the assignment
        to when they reported delivery, so it can only be too low, never a false alarm."""
        steps: dict[str, list[tuple[float, int]]] = defaultdict(list)
        for sale in self.sales.values():
            for rider, start, end in sale.assignments.values():
                steps[rider] += [(start, 1), (end or math.inf, -1)]
        most = 0
        for changes in steps.values():
            held = 0
            for _, change in sorted(changes):
                held += change
                most = max(most, held)
        return most

    def problems(self) -> list[str]:
        found = list(self.failures)
        sales = self.sales.values()
        if len(sales) != self.wanted:
            found.append(f"{self.wanted - len(sales)} orders were never created")
        if double := [s.id for s in sales if len(s.assignments) > 1]:
            found.append(f"{len(double)} orders were given to more than one rider: {double[:3]}")
        if self.most_held() > self.capacity:
            found.append(f"a rider held {self.most_held()} orders, over the limit {self.capacity}")
        if late := Counter(
            s.final.get("status") for s in sales if s.final.get("status") != "DELIVERED"
        ):
            found.append(f"orders not delivered in time: {dict(late)}")
        for sale in sales:
            riders = {rider for rider, _, _ in sale.assignments.values()}
            if sale.final.get("rider_id") and riders != {sale.final["rider_id"]}:
                found.append(f"order {sale.id} names a rider who did not win it")
        blocked = sum(n for (_, status), n in self.answers.items() if status == 429)
        if blocked:
            found.append(f"{blocked} requests were refused by the rate limit")
        broken = sum(n for (_, status), n in self.answers.items() if status >= 500)
        if broken:
            found.append(f"{broken} requests failed inside the server")
        for events in self.streams:
            if missing := {"snapshot", "status", "location", "eta"} - set(events):
                found.append(f"a tracking stream never sent {', '.join(sorted(missing))}")
        return found


class City:
    def __init__(self, http: httpx.AsyncClient, options: argparse.Namespace) -> None:
        self.http, self.options = http, options
        self.random = random.Random(options.seed)
        self.run = Run(options.capacity, options.orders)
        self.secret = os.environ.get("PAYMENT_WEBHOOK_SECRET") or TEST_SECRET
        self.tag = f"{time.time_ns():x}"
        self.pinged: dict[Place, float] = {}
        self.over = asyncio.Event()

    async def call(
        self, name: str, method: str, path: str, who: Actor | None = None, **more: Any
    ) -> httpx.Response:
        headers = more.pop("headers", {})
        if who:
            headers["Authorization"] = f"Bearer {who['token']}"
        start = time.perf_counter()
        reply = await self.http.request(method, path, headers=headers, **more)
        self.run.latency[name].append(time.perf_counter() - start)
        self.run.answers[name, reply.status_code] += 1
        return reply

    async def must(self, name: str, *args: Any, **more: Any) -> dict[str, Any]:
        reply = await self.call(name, *args, **more)
        if reply.status_code >= 400:
            raise RuntimeError(f"{name} answered {reply.status_code}: {reply.text[:200]}")
        body: dict[str, Any] = reply.json()
        return body

    # --- Customers and restaurants

    async def order(self, number: int, customer: Actor, restaurant: Actor, track: bool) -> None:
        key = {"Idempotency-Key": f"sim-{self.tag}-{number}"}
        body = {"restaurant_id": restaurant["id"]}
        # Sent twice at once, as an impatient phone would. Both must name the same order.
        first, again = await asyncio.gather(
            *(
                self.must("order", "POST", "/api/orders", customer, json=body, headers=dict(key))
                for _ in range(2)
            )
        )
        if first["id"] != again["id"]:
            self.run.failures.append("one Idempotency-Key made two orders")
        sale = self.run.sales[first["id"]] = Sale(first["id"], customer)
        async with self.tracking(sale) if track else _nothing():
            await self.pay(number, first)
            path = f"/api/orders/{sale.id}/status"
            for status in ("ACCEPTED", "READY"):
                await self.must("status", "POST", path, restaurant, json={"status": status})
            sale.ready = time.perf_counter()
            while self.options.look and not self.over.is_set():
                path = f"/api/orders/{sale.id}"
                if (await self.must("look", "GET", path, customer))["status"] == "DELIVERED":
                    break
                await asyncio.sleep(self.options.look)
            if track:
                await self.over.wait()

    async def pay(self, number: int, order: dict[str, Any]) -> None:
        event = {
            "id": f"evt-{self.tag}-{number}",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": order["total"]},
        }
        raw, stamp = json.dumps(event).encode(), str(int(time.time()))
        signed = hmac.new(self.secret.encode(), f"{stamp}.".encode() + raw, hashlib.sha256)
        good = {"X-Signature": f"t={stamp},v1={signed.hexdigest()}"}
        url = "/api/payments/webhook"
        if number % 10 == 0:
            forged = {"X-Signature": f"t={stamp},v1={'0' * 64}"}
            reply = await self.call("forged payment", "POST", url, content=raw, headers=forged)
            if reply.status_code < 400:
                self.run.failures.append("a forged payment was accepted")
        first = await self.must("payment", "POST", url, content=raw, headers=dict(good))
        again = await self.must("payment", "POST", url, content=raw, headers=dict(good))
        if first.get("duplicate") or not again.get("duplicate"):
            self.run.failures.append("a repeated payment was not recognised as a duplicate")

    @asynccontextmanager
    async def tracking(self, sale: Sale) -> AsyncIterator[None]:
        task = asyncio.create_task(self.follow(sale))
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def follow(self, sale: Sale) -> None:
        events: Counter[str] = Counter()
        self.run.streams.append(events)
        headers = {"Authorization": f"Bearer {sale.customer['token']}"}
        url = f"/api/orders/{sale.id}/track"
        async with self.http.stream("GET", url, headers=headers, timeout=None) as reply:
            name = ""
            async for line in reply.aiter_lines():
                if line.startswith("event:"):
                    name = line[6:].strip()
                    events[name] += 1
                # The first position is the last one known when the rider accepted, not a new ping.
                elif line.startswith("data:") and name == "location" and events[name] > 1:
                    place = json.loads(line[5:])
                    sent = self.pinged.get((place.get("lat"), place.get("lng")))
                    if sent:
                        self.run.ping_to_customer.append(time.perf_counter() - sent)

    # --- Riders

    async def rider(self, number: int, me: Actor, vanish_at: float | None) -> None:
        options, chance = self.options, random.Random(f"{self.options.seed}-{number}")
        here = _near(NEAR["lat"], NEAR["lng"], 1500, chance)
        jobs: dict[str, dict[str, Any]] = {}  # order ID -> the order, while this rider has it
        seen: set[str] = set()
        await asyncio.sleep(chance.random() * 0.5)
        start = last = time.perf_counter()
        next_ping = 0.0
        while not self.over.is_set():
            now = time.perf_counter()
            if vanish_at and now - start > vanish_at and not jobs:
                self.run.silent += 1
                return  # no more pings; offers still open must go to someone else
            stop = _next_stop(here, jobs)
            if stop:
                order_id, place = stop
                step = options.speed / 3.6 * (now - last)
                here, arrived = _towards(here, place, step)
                if arrived:
                    await self.arrive(me, jobs, order_id)
            last = now
            if now >= next_ping:
                next_ping = now + options.ping_seconds
                await self.ping(me, here)
            path = f"/api/riders/{me['id']}/offers"
            for offer in (await self.must("offers", "GET", path, me))["offers"]:
                if offer["offer_id"] in seen:
                    continue
                seen.add(offer["offer_id"])
                sale = self.run.sales.get(offer["order_id"])
                if sale and sale.offered is None:
                    sale.offered = time.perf_counter()
                if chance.random() < options.ignore:
                    self.run.ignored += 1
                elif await self.accept(me, offer):
                    order_id = offer["order_id"]
                    jobs[order_id] = await self.must("read", "GET", f"/api/orders/{order_id}", me)
            await asyncio.sleep(1)

    async def ping(self, me: Actor, here: Place) -> None:
        self.pinged[here] = time.perf_counter()
        body = {"lat": here[0], "lng": here[1]}
        await self.must("ping", "POST", f"/api/riders/{me['id']}/location", me, json=body)

    async def accept(self, me: Actor, offer: dict[str, str]) -> bool:
        path = f"/api/riders/{me['id']}/offers/{offer['offer_id']}/accept"
        replies = await asyncio.gather(
            *(self.call("accept", "POST", path, me) for _ in range(self.options.taps))
        )
        won = [r.json()["assignment_id"] for r in replies if r.status_code == 200]
        for assignment in won:
            sale = self.run.sales[offer["order_id"]]
            sale.assignments.setdefault(assignment, (me["id"], time.perf_counter(), None))
        return bool(won)

    async def arrive(self, me: Actor, jobs: dict[str, dict[str, Any]], order_id: str) -> None:
        status = "PICKED_UP" if jobs[order_id]["status"] == "READY" else "DELIVERED"
        told = time.perf_counter()
        path = f"/api/orders/{order_id}/status"
        jobs[order_id] = await self.must("status", "POST", path, me, json={"status": status})
        if status == "DELIVERED":
            del jobs[order_id]
            held = self.run.sales[order_id].assignments
            for assignment, (rider, start, _) in held.items():
                held[assignment] = (rider, start, told)

    # --- The whole run

    async def play(self) -> None:
        options = self.options
        body = {k: getattr(options, k) for k in ("riders", "restaurants", "customers")}
        body |= {"near": NEAR, "rider_capacity": options.capacity}
        reply = await self.call("actors", "POST", "/api/eval/actors", json=body)
        if reply.status_code == 404:
            sys.exit("The server has no /api/eval/actors. Set ENABLE_EVAL_ENDPOINTS=true there.")
        reply.raise_for_status()
        people = reply.json()

        vanishing = set(
            self.random.sample(range(options.riders), int(options.riders * options.silent))
        )
        riders = [
            asyncio.create_task(self.rider(n, r, options.seconds / 2 if n in vanishing else None))
            for n, r in enumerate(people["riders"])
        ]

        async def one(number: int) -> None:
            await asyncio.sleep(number * options.seconds / options.orders)
            customer = people["customers"][number % options.customers]
            restaurant = people["restaurants"][number % options.restaurants]
            await self.order(number, customer, restaurant, number < options.track)

        orders = [asyncio.create_task(one(n)) for n in range(options.orders)]
        try:
            await self.watch()
            self.over.set()
            results = await asyncio.gather(*riders, *orders, return_exceptions=True)
            errors = Counter(str(e) or type(e).__name__ for e in results if e is not None)
            self.run.failures += [f"{n} × {text}" for text, n in errors.most_common(5)]
            for sale in self.run.sales.values():
                path = f"/api/orders/{sale.id}"
                sale.final = await self.must("read", "GET", path, sale.customer)
        finally:
            for task in riders + orders:
                task.cancel()
            await asyncio.gather(*riders, *orders, return_exceptions=True)

    async def watch(self) -> None:
        """Until every order is delivered, or the time is up."""
        start = time.perf_counter()
        limit = self.options.seconds + self.options.grace
        shown = 0.0
        while (gone := time.perf_counter() - start) < limit:
            done = sum(
                any(end for _, _, end in s.assignments.values()) for s in self.run.sales.values()
            )
            if done == self.options.orders:
                return
            if gone - shown >= 15:
                shown = gone
                created = len(self.run.sales)
                print(f"{gone:4.0f} s  {created} ordered, {done} delivered", flush=True)
            await asyncio.sleep(0.5)


@asynccontextmanager
async def _nothing() -> AsyncIterator[None]:
    yield


def _near(lat: float, lng: float, metres: float, chance: random.Random) -> Place:
    distance, angle = metres * math.sqrt(chance.random()), chance.uniform(0, 2 * math.pi)
    scale = METRES * math.cos(math.radians(lat))
    return lat + distance * math.cos(angle) / METRES, lng + distance * math.sin(angle) / scale


def _apart(a: Place, b: Place) -> float:
    across = (b[1] - a[1]) * math.cos(math.radians(a[0]))
    return math.hypot(b[0] - a[0], across) * METRES


def _towards(here: Place, there: Place, step: float) -> tuple[Place, bool]:
    left = _apart(here, there)
    if left <= step:
        return there, True
    part = step / left
    return (here[0] + (there[0] - here[0]) * part, here[1] + (there[1] - here[1]) * part), False


def _next_stop(here: Place, jobs: dict[str, dict[str, Any]]) -> tuple[str, Place] | None:
    stops = []
    for order_id, order in jobs.items():
        spot = order["restaurant"] if order["status"] == "READY" else order["delivery_address"]
        stops.append((order_id, (spot["lat"], spot["lng"])))
    return min(stops, key=lambda stop: _apart(here, stop[1]), default=None)


def percentiles(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    if not ordered:
        return {}
    at = {"p50": 0.5, "p95": 0.95, "p99": 0.99, "max": 1.0}
    return {k: round(ordered[math.ceil(len(ordered) * p) - 1], 3) for k, p in at.items()}


def report(run: Run, options: argparse.Namespace, took: float) -> dict[str, Any]:
    sales = run.sales.values()
    assigned = [min(a[1] for a in s.assignments.values()) for s in sales if s.assignments]
    waits = [
        t - s.ready for t, s in zip(assigned, (s for s in sales if s.assignments), strict=True)
    ]
    problems = run.problems()
    return {
        "passed": not problems,
        "problems": problems,
        "settings": {k: v for k, v in vars(options).items() if k != "json"},
        "seconds": round(took, 1),
        "orders": {
            "created": len(run.sales),
            "delivered": sum(s.final.get("status") == "DELIVERED" for s in sales),
            "given_to_two_riders": sum(len(s.assignments) > 1 for s in sales),
        },
        "most_orders_one_rider_held": run.most_held(),
        "offers_ignored": run.ignored,
        "riders_gone_silent": run.silent,
        "refused_by_rate_limit": sum(n for (_, s), n in run.answers.items() if s == 429),
        "ready_to_first_offer_seconds": percentiles(
            [s.offered - s.ready for s in sales if s.offered and s.ready]
        ),
        "ready_to_assigned_seconds": percentiles(waits),
        "tracking_streams": len(run.streams),
        "ping_to_customer_seconds": percentiles(run.ping_to_customer),
        "request_seconds": {k: percentiles(v) for k, v in sorted(run.latency.items())},
        "answers": {f"{k} {s}": n for (k, s), n in sorted(run.answers.items())},
    }


def show(result: dict[str, Any]) -> None:
    def times(row: dict[str, float]) -> str:
        return ", ".join(f"{k} {v:.3f}" for k, v in row.items()) or "none"

    orders = result["orders"]
    print(f"\n{orders['delivered']} of {result['settings']['orders']} orders delivered", end="")
    print(f" in {result['seconds']} s")
    print(f"Orders given to two riders    {orders['given_to_two_riders']}")
    limit = result["settings"]["capacity"]
    print(f"Most orders one rider held    {result['most_orders_one_rider_held']} of {limit}")
    print(f"Refused by the rate limit     {result['refused_by_rate_limit']}")
    print(f"Offers ignored on purpose     {result['offers_ignored']}")
    print(f"Riders who went silent        {result['riders_gone_silent']}")
    print("Seconds, offers seen by asking once a second:")
    print(f"  ready to first offer        {times(result['ready_to_first_offer_seconds'])}")
    print(f"  ready to assigned           {times(result['ready_to_assigned_seconds'])}")
    print(f"  ping to customer's stream   {times(result['ping_to_customer_seconds'])}")
    for name, row in result["request_seconds"].items():
        print(f"  {name:<27} {times(row)}")
    print("PASSED" if result["passed"] else "FAILED")
    for problem in result["problems"]:
        print(f"  {problem}")


def parse(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    add = parser.add_argument
    add("--base-url", default="http://localhost:8000")
    add("--profile", choices=PROFILES, default="mixed")
    add("--orders", type=int)
    add("--riders", type=int, default=100)
    add("--restaurants", type=int)
    add("--customers", type=int)
    add("--capacity", type=int, default=2, help="orders one rider may hold")
    add("--seconds", type=float, default=120, help="time over which the orders arrive")
    add("--grace", type=float, default=180, help="extra time for the last deliveries")
    add("--ping-seconds", type=float, default=5)
    add("--speed", type=float, default=250, help="km/h; far above real, so that a run is short")
    add("--ignore", type=float, help="share of offers riders let expire")
    add("--silent", type=float, help="share of riders who stop sending pings halfway")
    add("--taps", type=int, help="how many times each accept is sent at once")
    add("--look", type=float, help="seconds between a customer's looks at an order; 0 for never")
    add("--track", type=int, default=20, help="orders followed on their live stream")
    add("--seed", type=int, default=1)
    add("--json", type=Path, help="also write the full report here")
    options = parser.parse_args(arguments)
    for name, value in ({"restaurants": 10, "look": 0.0} | PROFILES[options.profile]).items():
        if getattr(options, name) is None:
            setattr(options, name, value)
    if min(options.orders, options.riders, options.restaurants, options.customers) < 1:
        parser.error("orders, riders, restaurants, and customers must be at least 1")
    return options


async def simulate(options: argparse.Namespace) -> dict[str, Any]:
    limits = httpx.Limits(max_connections=300, max_keepalive_connections=300)
    async with httpx.AsyncClient(base_url=options.base_url, timeout=30, limits=limits) as http:
        city = City(http, options)
        start = time.perf_counter()
        await city.play()
        return report(city.run, options, time.perf_counter() - start)


def main() -> None:
    options = parse()
    print(f"{options.orders} orders over {options.seconds:g} s, {options.riders} riders,", end=" ")
    print(f"{options.base_url}")
    try:
        result = asyncio.run(simulate(options))
    except KeyboardInterrupt:
        sys.exit("\nStopped. Orders already placed stay on the server.")
    except httpx.TransportError as error:
        sys.exit(f"Cannot reach {options.base_url}: {type(error).__name__}")
    show(result)
    if options.json:
        options.json.write_text(json.dumps(result, indent=2) + "\n")
    sys.exit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
