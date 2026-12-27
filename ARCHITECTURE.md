# Architecture

How Tomato Live assigns each ready order to one nearby rider within seconds, and shows the customer
the rider moving. The [design documents](docs/README.md) go deeper; this page is the overview.

## Diagram

```mermaid
flowchart LR
  apps["Web apps and API clients"] -->|HTTPS| caddy["Caddy<br/>TLS"]
  caddy --> api["API, 2 processes<br/>FastAPI: HTTP and SSE"]
  provider["Payment provider"] -->|signed webhook| caddy

  api -->|"orders, offers, events<br/>in transactions"| pg[("PostgreSQL<br/>source of truth")]
  api <-->|"rider positions, live updates,<br/>rate limits"| redis[("Redis")]

  scheduler["Scheduler<br/>Celery beat"] -->|due jobs| redis
  redis -->|job queue| worker["Worker<br/>Celery"]
  worker -->|"publishes events, makes and expires<br/>offers, cancels stuck orders"| pg
  worker <-->|"nearest riders, live updates"| redis

  api -.-> outside["AI, maps, Google sign-in, Razorpay"]
```

One codebase and one image run as three processes: `api`, `worker`, and `scheduler`. Dispatch never
runs inside an HTTP request.

## An order's journey

1. `POST /api/orders` prices the basket from the menu and saves the order with its idempotency key.
   A repeat with the same key returns the same order.
2. The payment webhook is checked (signature, age, amount) and applied once. Only then can the
   restaurant accept.
3. The restaurant marks the food `READY`. The status and an `ORDER_READY` event commit together.
4. Within a second the event becomes a job. If a rider is already collecting from the same place for
   a customer in the same direction, they are asked first. Otherwise the worker finds the nearest free
   rider in Redis. It checks them in PostgreSQL and makes a 30-second offer. When food outnumbers
   free riders in an area, it searches further away.
5. The rider accepts, and is assigned. If they do not, the offer expires and goes to the next rider.
6. Every ping updates the position in Redis and reaches the customer's open stream with a new ETA.

```mermaid
stateDiagram-v2
  [*] --> PLACED
  PLACED --> ACCEPTED: restaurant, once paid
  ACCEPTED --> READY: restaurant
  READY --> PICKED_UP: handed over with the rider's code
  PICKED_UP --> DELIVERED: assigned rider, with the customer's code
  PLACED --> CANCELLED
  ACCEPTED --> CANCELLED
  READY --> CANCELLED
```

## Data model

```mermaid
erDiagram
  users ||--o| restaurants : runs
  users ||--o| riders : rides
  users ||--o{ orders : places
  restaurants ||--o{ menu_items : sells
  restaurants ||--o{ orders : receives
  orders ||--|{ order_items : contains
  orders ||--o{ payments : "paid by"
  orders ||--o{ order_events : history
  orders ||--o{ order_messages : "customer and rider"
  orders ||--o| dispatch_sessions : "search for a rider"
  orders ||--o{ dispatch_offers : "offered in"
  riders ||--o{ dispatch_offers : receives
  orders ||--o{ rider_assignments : "given to"
  riders ||--o{ rider_assignments : carries
```

Others hold idempotency keys, webhook events, outgoing events (the outbox), delay reasons, sign-in
sessions and codes, addresses, coupons, photos, and the audit log. Money is stored in paise, as
integers.

Redis holds only what can be rebuilt: the riders' positions (a GEO index, a last-seen index, and one
hash each), job queues, live update channels, rate limits, short-lived access checks, and cached map answers.

## The three hard questions

**How is double assignment prevented?** Accepting locks the order, its search, the offer, and the
rider in PostgreSQL, always in that order, then checks everything again. The database backs this up:
a partial unique index allows one active assignment per order, and a `CHECK` keeps each rider's count
within their capacity. A bug or a repeated job hits an error, not a second rider.

**What if a rider accepts after the timeout?** The database's clock decides, inside the same
transaction. The rider gets `409 OFFER_EXPIRED`, even if the job that expires offers has not run yet,
and the order goes to the next rider.

**How do location writes scale?** A ping is one atomic Redis script and never a PostgreSQL write. The
rider's right to ping is cached for 30 seconds. A laptop handled about 830 pings a second in one
process; 4,000 riders pinging every 5 seconds send 800. More API processes add capacity until Redis
itself is full, and riders could then be split by city.

## Trade-offs

| Choice | Why | What it costs |
|---|---|---|
| One codebase, three processes | One thing to test and deploy | Parts cannot be released separately |
| PostgreSQL locks, not Redis locks | The lock and the data commit together, and a crash releases it | A rider's accepts happen one at a time |
| Events saved with the order (outbox) | No event is lost if Redis or a process stops | Up to a second of delay, and jobs must tolerate repeats |
| One offer at a time per order | The nearest rider gets a fair chance, with no races between riders | An ignored offer costs 30 seconds |
| SSE, not WebSocket | Updates go one way, and browsers reconnect by themselves | A missed update is not replayed; the client gets the full state again |
| ETA from straight-line distance × 1.3 at 20 km/h | Fast, free, and needs no outside service | It ignores traffic |
| AI answers checked against the order | A wrong status or number never reaches the customer | Some good answers are replaced by plain ones |
| One server | Cheap and simple | No failover: if the server stops, so does the site |

## If something fails

| What stops | What happens |
|---|---|
| Redis | Pings and tracking return `503`; orders and payments go on. Events wait and are sent later |
| Worker or scheduler | Events and searches wait in PostgreSQL and continue on restart |
| AI, map search, or routing | Plain answers, moving the pin by hand, and straight lines |
| The payment provider's webhook | The app asks the provider itself after a minute, then less often as the payment ages |

## What would come next

A second server with managed databases, an ETA that knows about traffic and a rider's other stops, and
masked phone calls.
