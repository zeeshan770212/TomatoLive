# Tomato Live — Dispatch Engine & Concurrency Design

| Field | Value |
|---|---|
| Document ID | TML-DISP-004 |
| Version | 1.2 |
| Status | Implemented; where they differ, the code decides |
| Date | 21 December 2026 |
| Scope | Asynchronous rider discovery, sequential offers, offer expiry, assignment, rider capacity, concurrency control, retry and recovery |
| Related documents | `01-system-architecture.md`, `02-database-design.md`, `03-order-and-payment-lifecycle.md`, `05-location-and-tracking.md`, `06-api-contracts.md`, `07-deployment-testing-and-operations.md` |

---

## 1. Purpose

This document defines the dispatch subsystem for Tomato Live. It specifies how an order that becomes `READY` is asynchronously matched with a nearby eligible rider, how the offer is delivered and expires, how a rider accepts it, and how the system prevents duplicate assignments and rider-capacity violations under concurrent execution.

Dispatch is the most concurrency-sensitive part of the assignment. The design must remain correct when:

- the queue delivers the same job more than once;
- multiple workers process jobs for the same order;
- multiple orders are competing for the same rider's final capacity slot;
- a rider accepts while an expiry worker is processing the same offer;
- a rider accepts while the order is being cancelled;
- workers crash before or after committing a database transaction;
- Redis contains stale location data or is temporarily unavailable;
- the API receives a duplicate or delayed acceptance request.

The core rule is:

> **Redis discovers candidate riders. PostgreSQL decides whether an offer can be created and whether an assignment can be committed.**

No correctness-critical decision is based solely on a Redis GEO result, a queue message, or an in-memory application check.

## 2. Scope and requirement mapping

This design covers the following requirements from the problem statement:

- Dispatch starts when an order becomes `READY`.
- Dispatch runs asynchronously through a queue and worker, never inside the restaurant's HTTP request.
- The system searches for the nearest available rider within a configurable radius.
- The rider has 30 seconds to accept an offer.
- If the offer is not accepted in time, dispatch offers the order to the next eligible rider.
- The system must never create two active assignments for one order.
- The system must never assign more active orders to a rider than the rider's configured capacity.
- The required rider-offers endpoint returns pending offers in the required response shape.
- The required offer-accept endpoint rejects expired, invalid, already-consumed, or unauthorized offers.
- The evaluator may run 100 riders and 300 orders concurrently over two minutes and expects zero double assignments.

This document does not redefine the complete order state machine, payment webhook contract, rider GPS request contract, or SSE protocol. Those belong to `03-order-and-payment-lifecycle.md`, `05-location-and-tracking.md`, and `06-api-contracts.md` respectively.

## 3. Design principles

1. **Asynchronous dispatch:** the restaurant status endpoint records `READY` and a durable dispatch intent, then returns. It does not search for riders or wait for offer acceptance.
2. **Sequential offers:** one order has at most one pending offer at a time. Candidates are tried in nearest-first order, after riders who can add the order to a trip (Section 8.8).
3. **At-least-once processing:** queue jobs can be delivered more than once. Dispatch handlers must be idempotent.
4. **PostgreSQL is authoritative:** order status, dispatch session, offer state, assignment state, and rider capacity live in PostgreSQL.
5. **Redis is a discovery index:** location freshness and proximity are used to find candidates, not to prove assignment eligibility.
6. **Assignment is atomic:** offer acceptance, assignment insertion, and capacity increment commit together or do not happen.
7. **Capacity is committed on assignment, screened on offer:** only an assignment changes `active_order_count`, but unexpired pending offers are counted before another offer is sent to the same rider.
8. **Database time is authoritative:** the 30-second offer deadline is evaluated using PostgreSQL time.
9. **No long network calls while holding critical row locks:** Redis candidate discovery happens before the short transaction that creates an offer.
10. **Recovery is designed in:** a sweeper that runs every second expires offers and resumes searches from the database alone.
11. **History is retained:** rejected, expired, and cancelled offers remain available for audit and operational analysis.
12. **Fail closed:** when authoritative state cannot be checked, the system does not create an assignment.

## 4. Dispatch domain model

Dispatch is separate from the customer-facing order lifecycle. An order can remain `READY` while dispatch searches for a rider, waits for an offer, or temporarily has no candidates.

The PostgreSQL model defined in `02-database-design.md` contains three central entities:

| Entity | Purpose | Authority |
|---|---|---|
| `dispatch_sessions` | Overall dispatch lifecycle for one READY order | Dispatch lifecycle |
| `dispatch_offers` | Each sequential attempt to offer an order to one rider | Offer lifecycle/history |
| `rider_assignments` | Successful rider-to-order assignment history | Assignment and rider workload |

The `riders` table contains `capacity`, `active_order_count`, `is_enabled`, and `is_accepting_orders`. The counter is updated transactionally with assignment creation and release.

### 4.1 Dispatch session states

The schema-defined session states are:

- `SEARCHING`: eligible to discover and offer to a candidate;
- `OFFER_PENDING`: one offer is currently awaiting a rider response;
- `ASSIGNED`: a rider has accepted and the active assignment transaction has committed;
- `EXHAUSTED`: no eligible candidate was found up to the maximum radius; the session may be retried later;
- `CANCELLED`: the order was cancelled or is no longer eligible for dispatch.

State transitions:

```mermaid
stateDiagram-v2
    [*] --> SEARCHING: Order becomes READY
    SEARCHING --> OFFER_PENDING: Offer committed
    OFFER_PENDING --> ASSIGNED: Rider acceptance committed
    OFFER_PENDING --> SEARCHING: Offer expires or is rejected
    SEARCHING --> EXHAUSTED: No eligible candidate this round
    EXHAUSTED --> SEARCHING: Retry/escalation becomes due
    SEARCHING --> CANCELLED: Order cancelled
    OFFER_PENDING --> CANCELLED: Order cancelled
    EXHAUSTED --> CANCELLED: Order cancelled
    ASSIGNED --> CANCELLED: Pre-pickup cancellation and assignment release
```

`CANCELLED` is terminal. `ASSIGNED` changes only if the order is cancelled before pickup. `EXHAUSTED` is a recoverable waiting state rather than proof that the order can never be assigned.

### 4.2 Offer states

The schema-defined offer states are:

- `PENDING`: waiting for the addressed rider;
- `ACCEPTED`: accepted and used to create the assignment;
- `REJECTED`: the rider tried to accept but was disabled, not accepting orders, or full;
- `EXPIRED`: the acceptance deadline passed before a valid acceptance;
- `CANCELLED`: the order or dispatch session was cancelled before the offer was consumed.

Allowed transitions:

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> ACCEPTED: Valid acceptance wins
    PENDING --> REJECTED: Eligibility lost at acceptance
    PENDING --> EXPIRED: Deadline passes
    PENDING --> CANCELLED: Order or session cancelled
```

Terminal offer states cannot be changed into another terminal state. In particular, `EXPIRED` cannot become `ACCEPTED` and `ACCEPTED` cannot become `EXPIRED`.

### 4.3 Assignment states

The schema-defined assignment states are:

- `ASSIGNED`: accepted by rider; capacity is occupied;
- `PICKED_UP`: rider has collected the order; capacity remains occupied;
- `COMPLETED`: order delivered; capacity released;
- `CANCELLED`: assignment released under an allowed pre-pickup cancellation flow; capacity released.

`ASSIGNED` and `PICKED_UP` are active states. `COMPLETED` and `CANCELLED` are terminal states and do not count against rider capacity.

## 5. Dispatch lifecycle overview

```mermaid
flowchart TD
    A[Restaurant marks order READY] --> B[Order transaction updates status]
    B --> C[Create dispatch session and ORDER_READY outbox event]
    C --> D[Outbox publisher enqueues dispatch job]
    D --> E[Dispatch worker receives job]
    E --> F[Read order and session state]
    F --> G[Discover nearby fresh riders in Redis GEO]
    G --> H[Filter candidates against PostgreSQL eligibility]
    H --> I{Eligible candidate not tried this round?}
    I -- Yes --> J[Transactionally create one PENDING offer]
    J --> K[Notify rider / expose through offers API]
    K --> L{Accepted before deadline?}
    L -- Yes --> M[Atomic assignment and capacity transaction]
    M --> N[Session ASSIGNED]
    L -- No --> O[Expire or reject offer]
    O --> P[Return session to SEARCHING]
    P --> E
    I -- No --> Q[Session EXHAUSTED and schedule retry]
    Q --> R[Retry/escalation scheduler]
    R --> E
```

The flow has two independent outcomes:

- **Successful assignment:** the offer is accepted, an assignment is inserted, rider capacity is incremented, and the session becomes `ASSIGNED` in one transaction.
- **No immediate assignment:** dispatch returns to `SEARCHING` or `EXHAUSTED` and retries according to policy. The order remains `READY` while the search goes on. If no rider is found within `ORDER_RIDER_SEARCH_TIMEOUT_MINUTES` (45), it is cancelled and refunded.

## 6. Triggering dispatch when an order becomes READY

### 6.1 Source of the trigger

The restaurant calls the required endpoint:

```http
POST /api/orders/{order_id}/status
Authorization: Bearer <restaurant-jwt>
Content-Type: application/json

{
  "status": "READY"
}
```

The Order module validates that:

- the user is the restaurant that owns the order, or operations staff (recorded as an override);
- the current order status is `ACCEPTED`;
- payment has succeeded;
- the requested transition is legal.

The order transition and dispatch intent must be committed together.

### 6.2 READY transaction

Within one PostgreSQL transaction:

1. Lock the order row.
2. Validate the current status and actor authorization.
3. Change `orders.status` from `ACCEPTED` to `READY`.
4. Append a `STATUS_CHANGED` record to `order_events`.
5. Insert one `dispatch_sessions` row with status `SEARCHING`, initial search radius, and zero attempts.
6. Insert an `ORDER_READY` event into `outbox_events`.
7. Commit.

The unique constraint on `dispatch_sessions.order_id` prevents a second session for the same order. If a client retries the status request after a timeout, the service must return the current state or a conflict according to the API contract; it must not create another session.

### 6.3 HTTP response behaviour

The restaurant API does not wait for:

- Redis GEO queries;
- rider candidate filtering;
- rider notifications;
- the 30-second acceptance period;
- retries or subsequent rider offers.

It returns after the database transaction commits. The response confirms that the order is `READY`; it does not promise that a rider has already been assigned.

## 7. Queue and worker design

### 7.1 Queue technology

Dispatch uses Celery with Redis as the broker, as selected in `01-system-architecture.md`. The application image is shared by the API and worker processes.

The tasks are:

| Task | Trigger | Purpose |
|---|---|---|
| `dispatch.order(order_id, event_id)` | `ORDER_READY` or `DISPATCH_RETRY` outbox event | Find and offer to the next candidate |
| `dispatch.recover` | Every second | Expire overdue offers; resume searches that are due or lost |
| `dispatch.check_invariants` | Every minute | Log broken invariants (Section 18.2) |

The queue payload contains only stable identifiers, not mutable copies of business records. The worker reloads authoritative state from PostgreSQL.

Example logical payload:

```json
{
  "event_id": "<outbox-event-uuid>",
  "order_id": "<order-uuid>"
}
```

### 7.2 At-least-once delivery

The design assumes a queue task may run more than once. This is normal for a reliable background-processing system.

A duplicate `dispatch.order` task must not create another pending offer. The worker checks the current order, session, assignment, and pending-offer state under database locks before inserting an offer.

The database is the deduplication boundary. Celery task IDs or broker delivery semantics are not used as the only correctness mechanism.

### 7.3 Worker acknowledgement and retry

A worker should acknowledge successful processing only after it has completed the relevant database operation. For transient infrastructure failures, use bounded retries with exponential backoff and jitter. Do not retry permanent business outcomes such as an order already assigned or cancelled.

A worker crash before transaction commit leaves no partial offer or assignment. A crash after commit but before acknowledging the queue message may cause redelivery; the duplicate task observes the committed state and exits safely.

### 7.4 No network calls under critical locks

Do not hold PostgreSQL row locks while performing a Redis GEO search, waiting for a push-notification provider, or calling an LLM. Candidate discovery and notification delivery happen outside the short transaction that persists the offer or assignment.

## 8. Rider candidate discovery

### 8.1 Search origin

The search origin is the restaurant pickup coordinate stored in the `restaurants` row. The delivery destination is not used for the first-stage nearest-pickup rider selection in v1.

### 8.2 Redis GEO index

The Location module maintains the city rider location index in Redis. The key selected in the initial design is:

```text
riders:geo:city
```

The member is the rider UUID; the coordinate is longitude and latitude. Redis GEO expects longitude before latitude.

Illustrative write:

```text
GEOADD riders:geo:city 78.4867 17.3850 <rider-uuid>
```

Candidate discovery uses a radius query sorted by distance:

```text
GEOSEARCH riders:geo:city
  FROMLONLAT <restaurant-lng> <restaurant-lat>
  BYRADIUS <radius-km> km
  ASC
  WITHDIST
```

The exact Redis client syntax may differ, but the behaviour must be equivalent: return candidate rider IDs and their distance from the restaurant, nearest first.

### 8.3 Location freshness filter

The companion Redis sorted set is:

```text
riders:last_seen
```

Each rider's score is the server-received last-seen timestamp, expressed as Unix epoch milliseconds. The Location module owns this key and its update semantics.

A rider is considered location-fresh when:

```text
server_now - rider_last_seen <= RIDER_OFFLINE_SECONDS
```

The required offline threshold is 60 seconds. Candidates with no last-seen score or a stale score are excluded even if a GEO member remains in Redis.

Location writes should update the GEO entry and last-seen score atomically in Redis (for example, through a Lua script or an atomic server-side operation). Offline cleanup removes stale riders from the GEO index; the freshness filter remains necessary as a defensive check.

### 8.4 Candidate filtering in PostgreSQL

Redis gives a proximity-ordered candidate list. The Dispatch module batch-loads the corresponding PostgreSQL `riders` rows and excludes candidates that:

- no longer have a rider profile;
- have `is_enabled = FALSE`;
- have `is_accepting_orders = FALSE`;
- currently have `active_order_count + unexpired pending offers >= capacity`;
- have already received an offer for this order in the current search round, enforced by the unique `(order_id, search_round, rider_id)` constraint.

The authenticated user ID and role are not inferred from a candidate ID. They are checked in the offer acceptance API, independently of candidate discovery.

### 8.5 Candidate order and deterministic tie handling

Candidates are considered by Redis-reported distance ascending. For equal or effectively equal distances, use a stable secondary sort by rider UUID so repeated searches are deterministic for the same candidate set.

Store the selected candidate's distance in `dispatch_offers.distance_m` as a snapshot for audit and dispatch analysis. This value is not used as a future source of truth for current rider location.

### 8.6 Candidate batch size

The implementation may cap the number of candidates fetched in one pass to protect memory and query size. The limit must be configurable and large enough for the supplied evaluation population. If the first batch contains no eligible rider still untried this round, the worker must be able to fetch or continue to the next candidate batch within the radius rather than incorrectly declaring the search exhausted.

### 8.7 Candidate discovery is not assignment authorization

A candidate can become full, disabled, or unavailable after Redis discovery. The offer-creation transaction rechecks durable PostgreSQL eligibility. The acceptance transaction checks capacity again under a rider-row lock. This second check is mandatory.

Redis may be temporarily stale; a stale candidate must never bypass the PostgreSQL checks. Conversely, PostgreSQL does not store every GPS ping; current proximity and the 60-second freshness rule come from Redis.

### 8.8 Two orders on one route

Before looking for the nearest rider, dispatch looks for one who can add the order to a trip. The rider must:

- hold exactly one order, not yet picked up, from the same restaurant or one within 300 m;
- be online within 2 km, accepting orders, with a free place;
- pass both customers with at most `DISPATCH_BATCH_MAX_DETOUR_M` (1 km) of extra travel for the later one.

The smallest detour wins. If nobody qualifies, or the rider ignores the offer, the ordinary nearest-rider search applies. This step only suggests a rider: the offer is made and accepted by the same transactions. Making the offer also rechecks that the first order has not left. `dispatch_offers.batched_with_order_id` records the first order.

### 8.9 Surge

An area is in a surge when at least `DISPATCH_SURGE_MIN_WAITING` (5) orders near the restaurant are searching for a rider, and they outnumber the free places of online riders within the normal maximum radius. While it lasts, a search reaches `DISPATCH_SURGE_MAX_RADIUS_M` (12 km instead of 8 km) and batching accepts twice the detour. It is measured anew for every search, so it ends by itself. Prices and rider pay do not change. `dispatch_offers.is_surge` records it, and the operations screen names the restaurants.

## 9. Search and retry policy

### 9.1 Initial policy

The defaults are:

| Setting | Initial value | Meaning |
|---|---:|---|
| `DISPATCH_INITIAL_RADIUS_M` | `3000` | First candidate search radius (configurable assumption) |
| `DISPATCH_MAX_RADIUS_M` | `8000` | Maximum search radius (configurable assumption) |
| `DISPATCH_OFFER_TIMEOUT_SECONDS` | `30` | Required offer acceptance window |
| `RIDER_OFFLINE_SECONDS` | `60` | Required rider inactivity threshold |
| `DISPATCH_NO_CANDIDATE_RETRY_SECONDS` | `5` | Wait before searching again when no candidate is found |
| `DISPATCH_CANDIDATE_BATCH_SIZE` | `100` | Candidate batch size |

Only the 30-second offer window and 60-second offline threshold are fixed by the brief. Radius, candidate limit, and no-candidate retry are configurable initial assumptions, not evaluator-mandated constants.

### 9.2 Radius expansion

If no eligible candidate exists at the current radius, the same task immediately searches the next radius (multiplied by `DISPATCH_RADIUS_EXPANSION_FACTOR`, capped at `DISPATCH_MAX_RADIUS_M`) until it finds one or reaches the maximum. Expansion never waits for a retry interval, so a lone rider 7 km away is found in one pass.

Do not expand the radius while a pending offer exists. The next candidate search begins only after the current offer expires or is rejected.

### 9.3 No-candidate behaviour

If no eligible candidate is available:

1. Lock the order and dispatch session.
2. Reconfirm the order is still `READY` and no active assignment or pending offer exists.
3. Set the session to `EXHAUSTED` and increment `search_round`, so riders already tried become eligible again.
4. Set `search_radius_m` to `DISPATCH_MAX_RADIUS_M` and store a `next_attempt_at` time.
5. Store a safe diagnostic code such as `NO_ELIGIBLE_CANDIDATE`.
6. Commit.

The scheduler later finds due `EXHAUSTED` sessions and changes them back to `SEARCHING` transactionally before enqueueing a new dispatch task. A newly online rider can therefore become eligible without recreating the order.

### 9.4 Previously offered riders and search rounds

Within one search round, an order is offered to a rider at most once. The unique `(order_id, search_round, rider_id)` constraint enforces this, so a rider who lets an offer expire is skipped while others nearby are tried.

When every eligible rider in range has been tried, the round ends and the next one starts after `DISPATCH_NO_CANDIDATE_RETRY_SECONDS`. Riders from earlier rounds can then be offered the order again, so an order is never permanently stuck because the only nearby rider missed one offer. The wait between rounds prevents a tight loop. Riders who are full are filtered out before an offer is made, so being busy never uses up a rider's turn.

## 10. Creating a dispatch offer

### 10.1 Preconditions

Before inserting an offer, the worker must establish:

- the order exists and has status `READY`;
- the dispatch session exists and is `SEARCHING`;
- no active assignment exists for the order;
- no non-expired pending offer exists for the order;
- the candidate has a fresh location snapshot from Redis;
- the candidate is enabled and accepts work;
- the candidate's active assignments plus unexpired pending offers are below capacity;
- the candidate has not already been offered this order in the current search round.

This check runs under the rider row lock, so concurrent workers cannot send one rider more offers than they have free slots. It does not change `active_order_count`; expired offers stop counting automatically.

### 10.2 Transaction sequence

Candidate discovery happens before this transaction. Once a candidate is selected, create the offer in a short PostgreSQL transaction:

1. Lock the order row.
2. Lock the dispatch session row.
3. Verify the order remains `READY`.
4. Verify the session is still `SEARCHING` in the same `search_round`. This also rules out an open offer or an active assignment.
5. Lock the candidate rider row, then recheck `is_enabled`, `is_accepting_orders`, and `active_order_count + unexpired PENDING offers < capacity`. If the rider no longer qualifies, roll back and try the next candidate.
6. Insert `dispatch_offers` with status `PENDING`, the next `sequence_no`, distance snapshot, `offered_at`, and database-calculated `expires_at`.
7. Increment session `attempt_count`, set `last_attempt_at`, change status to `OFFER_PENDING`, and clear `next_attempt_at`.
8. Commit. Riders already tried this round are filtered out beforehand; the unique indexes are the final guard.

The offer deadline should be calculated using database time, conceptually:

```sql
expires_at = clock_timestamp() + INTERVAL '30 seconds'
```

The worker must not set `expires_at` based on a rider-device timestamp or a timestamp captured before candidate discovery.

### 10.3 Race protection

The transaction locks the order and session before checking the pending-offer condition. The partial unique index on `dispatch_offers(order_id) WHERE status = 'PENDING'` is the final database safeguard.

The unique `(order_id, search_round, rider_id)` and `(order_id, sequence_no)` constraints protect offer history and sequence allocation. Because the session row is locked, two workers cannot allocate the same next sequence number successfully.

### 10.4 Offer notification

The offer must be visible through the required endpoint:

```http
GET /api/riders/{rider_id}/offers
Authorization: Bearer <rider-jwt>
```

The endpoint returns pending, unexpired offers for the authenticated rider in the exact required shape:

```json
{
  "offers": [
    {
      "offer_id": "<offer-uuid>",
      "order_id": "<order-uuid>"
    }
  ]
}
```

There are no push notifications. The rider app polls `GET /api/riders/{rider_id}/dashboard`, which shows the same open offers with more detail.

## 11. Offer acceptance

### 11.1 Required endpoint

```http
POST /api/riders/{rider_id}/offers/{offer_id}/accept
Authorization: Bearer <rider-jwt>
```

The `rider_id` path parameter must match the rider profile belonging to the authenticated JWT subject. The server must not trust the path parameter as proof of identity.

### 11.2 Acceptance preconditions

The acceptance is valid only when all of the following are true:

1. The authenticated user is a rider.
2. The path rider ID is the authenticated rider's profile ID.
3. The offer exists and belongs to this rider.
4. The offer is `PENDING`.
5. `expires_at` is later than PostgreSQL time at the conditional transition.
6. The order is still `READY`.
7. The dispatch session is `OFFER_PENDING`.
8. The order has no active assignment.
9. The rider is enabled and accepting orders.
10. The rider has remaining capacity.

Location age is deliberately not a condition. An authenticated accept request proves the rider is online, and rejecting it would break the promised 30-second window for a rider whose last ping was 45 seconds old when the offer was sent.

### 11.3 Atomic transaction

Use PostgreSQL `READ COMMITTED` with explicit locks and constraints. Follow the shared lock order defined in `02-database-design.md`:

1. `orders` row;
2. `dispatch_sessions` row;
3. `dispatch_offers` row;
4. any active `rider_assignments` row;
5. `riders` row;
6. related assignment/event/outbox inserts.

The transaction proceeds as follows:

1. Lock the order row with `SELECT ... FOR UPDATE`.
2. Lock the dispatch session row.
3. Lock the offer row.
4. Verify the offer belongs to the authenticated rider.
5. Verify the order is still `READY`, the session is `OFFER_PENDING`, and no active assignment exists.
6. Verify the offer remains `PENDING` and its deadline is later than `clock_timestamp()`.
7. Lock the rider row with `SELECT ... FOR UPDATE`.
8. Recheck `is_enabled` and `is_accepting_orders`.
9. Verify `active_order_count < capacity`.
10. Transition the offer to `ACCEPTED`.
11. Insert a `rider_assignments` row with status `ASSIGNED`.
12. Increment `riders.active_order_count` by one.
13. Set the dispatch session status to `ASSIGNED` and clear its retry timestamp.
14. Insert an `order_events` record for `RIDER_ASSIGNED` (the order status remains `READY`).
15. Insert a `RIDER_ASSIGNED` outbox event.
16. Commit.

The offer transition, assignment insert, capacity increment, session update, and associated event records are one atomic unit. The service must never commit an `ACCEPTED` offer without an active assignment, or an active assignment without the corresponding capacity increment.

### 11.4 Capacity update

The rider row is locked before the capacity check, and the counter is increased in the same transaction as the
assignment insert.

The check constraint `0 <= active_order_count AND active_order_count <= capacity` is a final database safeguard. The partial unique index on active assignments is the final order-level safeguard.

### 11.5 Success response

Illustrative response:

```json
{
  "offer_id": "<offer-uuid>",
  "order_id": "<order-uuid>",
  "assignment_id": "<assignment-uuid>",
  "status": "ACCEPTED"
}
```

The order's customer-facing status remains `READY` until pickup is confirmed: by the restaurant with the rider's pickup code, or by the rider for evaluation orders, which have no codes.

## 12. Capacity model

### 12.1 What counts against capacity

Only accepted active assignments change `active_order_count`. Unexpired pending offers are added to it when deciding whether to send the rider another offer.

| Record state | Consumes capacity? |
|---|---:|
| Pending offer | Not in the counter; counted when creating offers |
| Accepted offer with `ASSIGNED` assignment | Yes |
| Assignment `PICKED_UP` | Yes |
| Assignment `COMPLETED` | No |
| Assignment `CANCELLED` | No |
| Rejected / expired / cancelled offer without assignment | No |

This spreads a burst of orders across riders. A pending offer blocks a slot for at most 30 seconds, and the capacity recheck at acceptance remains the final guard (for example, if an admin lowers a rider's capacity while an offer is open).

### 12.2 Capacity invariant

For every rider:

```text
0 <= active_order_count <= capacity
```

And:

```text
active_order_count
  = COUNT(rider_assignments WHERE rider_id = rider.id
          AND status IN ('ASSIGNED', 'PICKED_UP'))
```

The counter and the assignment rows must agree. The counter is a transactional denormalization for fast screening; assignment rows are the detailed source for workload history and reconciliation.

### 12.3 Concurrent assignment to one rider

Example: rider capacity is two and there is one current active assignment. Two different order acceptances arrive concurrently.

Both acceptance transactions lock their own order/session/offer records, then attempt to lock the same rider row. PostgreSQL serializes them on that rider row:

- Transaction A acquires the lock, sees count `1`, increments to `2`, inserts assignment, and commits.
- Transaction B then acquires the lock, sees count `2`, and cannot increment. It does not insert an assignment.

The result is one successful assignment and one capacity rejection. The counter never becomes three.

### 12.4 Capacity release

Capacity is released exactly once when an active assignment transitions to `COMPLETED` or `CANCELLED`.

The release transaction must:

1. Lock the order row.
2. Lock the assignment row.
3. Confirm the assignment is in `ASSIGNED` or `PICKED_UP` as allowed by the requested operation.
4. Lock the rider row.
5. Transition the assignment to `COMPLETED` or `CANCELLED`.
6. Decrement `active_order_count` by one.
7. Update order/session state as applicable.
8. Insert audit and outbox records.
9. Commit.

A repeated completion or cancellation sees a terminal assignment state and must not decrement the counter again. The order lifecycle and cancellation rules are specified in `03-order-and-payment-lifecycle.md`.

## 13. Offer timeout and expiry

The sweeper in Section 13.2 runs every second and is the only expiry mechanism. It is fast enough and survives restarts.

### 13.1 Deadline

Each offer has a database-generated deadline:

```text
expires_at = offered_at + 30 seconds
```

The exact acceptance condition is:

```text
status = PENDING AND expires_at > clock_timestamp()
```

An offer is expired when:

```text
status = PENDING AND expires_at <= clock_timestamp()
```

The comparison uses PostgreSQL time at execution. Client clocks are never used to decide whether an offer is still valid.

### 13.2 Periodic expiry sweeper

A periodic sweeper queries for overdue pending offers:

```sql
SELECT id
FROM dispatch_offers
WHERE status = 'PENDING'
  AND expires_at <= clock_timestamp();
```

Up to 200 overdue offers are read per run without locking. Each is then expired in its own transaction, which checks again under the locks.

### 13.3 Expiry transaction

For each due offer:

1. Lock the order row.
2. Lock the dispatch session row.
3. Lock the offer row.
4. Confirm offer status is `PENDING` and `expires_at <= clock_timestamp()`.
5. Change offer status to `EXPIRED` and set `responded_at`.
6. If the order remains `READY`, session remains `OFFER_PENDING`, and no active assignment exists, change session to `SEARCHING` and set `next_attempt_at` 30 seconds ahead. If the job has not run by then it was lost, and the sweeper sends another.
7. Insert a `DISPATCH_RETRY` outbox event.
8. Commit.

The next dispatch task discovers the next nearest eligible rider, excluding riders already offered this order in the current search round.

### 13.4 Acceptance versus expiry race

The expiry worker and acceptance endpoint both lock the same order/session/offer records in the same order.

Only one valid terminal transition can commit:

- If acceptance obtains the locks while the deadline is still in the future and commits the assignment, expiry observes `ACCEPTED` and does nothing.
- If expiry obtains the locks after the deadline and commits `EXPIRED`, acceptance observes a terminal offer and returns a conflict.
- If acceptance obtains the locks after the deadline, the conditional deadline check fails; it cannot create an assignment.

The invariant is:

> **One offer can have exactly one terminal outcome, and an expired offer can never produce an assignment.**

## 14. Rider rejection

There is no endpoint for declining an offer; an ignored offer expires after 30 seconds. `REJECTED` is used when a rider
tries to accept but is disabled, not accepting orders, or full. The search then continues with the next rider.

## 15. Dispatch cancellation

When an order becomes `CANCELLED` before pickup, dispatch must stop.

### 15.1 Pending offer exists

Within the order cancellation transaction:

1. Lock the order.
2. Lock the dispatch session.
3. Lock the pending offer, if one exists.
4. Transition order to `CANCELLED`.
5. Transition pending offer to `CANCELLED`.
6. Set dispatch session to `CANCELLED`.
7. Write order/audit/outbox events.
8. Commit.

A late rider acceptance then sees a cancelled order/session or terminal offer and is rejected.

### 15.2 Assignment already exists, not yet picked up

If cancellation is allowed by the lifecycle policy after assignment but before pickup, the cancellation transaction also locks the active assignment and rider, marks the assignment `CANCELLED`, decrements rider capacity once, and sets the dispatch session `CANCELLED`.

### 15.3 Already picked up

Normal order cancellation is not allowed after `PICKED_UP` in v1. An incident or refund process must not silently mutate the ordinary dispatch assignment lifecycle. The detailed policy is in `03-order-and-payment-lifecycle.md`.

## 16. Transaction and lock strategy

### 16.1 Isolation level

Use PostgreSQL `READ COMMITTED` with explicit row locks and constraints for dispatch correctness. Do not switch all operations to `SERIALIZABLE` by default. Higher isolation does not replace the explicit state checks, locking order, or unique constraints.

### 16.2 Global lock order

For transactions touching dispatch-owned records, follow the order already established in `02-database-design.md`:

1. `orders` row;
2. `payments` row, when needed;
3. `dispatch_sessions` row, when present;
4. `dispatch_offers` row;
5. `rider_assignments` row;
6. `riders` row;
7. order-event/outbox inserts.

All code paths that touch the same records follow this order: accept, expire, cancellation, pickup, completion, and assignment release. `RowLocks` raises an error if one does not.

### 16.3 Keep transactions short

Do not:

- call Redis while holding the order or rider lock;
- send push notifications before committing;
- call the LLM;
- wait for the 30-second timeout;
- perform road routing;
- run a large candidate scan inside the transaction.

Perform reads that can be safely performed before the transaction, then revalidate all business-critical facts under the required database locks.

### 16.4 Deadlocks and transient failures

A deadlock may still occur due to interactions with other transaction paths. Detect PostgreSQL deadlock errors and retry the entire transaction a small, bounded number of times with jitter, provided the transaction is idempotent. Do not retry permanent business conflicts as infrastructure failures.

## 17. Important concurrency scenarios

### 17.1 Duplicate dispatch job for the same order

**Scenario:** two workers receive the same `ORDER_READY` event.

**Protection:** both may perform Redis discovery, but they then lock the same order and dispatch session. The first creates a pending offer and changes session to `OFFER_PENDING`. The second observes that state and exits. The partial unique pending-offer index is an additional safeguard.

**Expected result:** one pending offer, one offer sequence number, no duplicate assignment.

### 17.2 Two different riders attempt to accept the same order

**Scenario:** two acceptance requests race for the same order (for example, due to stale client state or a duplicate/incorrect offer record).

**Protection:** the order row is locked first. The first successful transaction inserts an active assignment and commits. The second sees the active assignment or non-pending offer. The partial unique index on active assignments is the final safeguard.

**Expected result:** at most one active assignment.

### 17.3 Two orders compete for one rider's final slot

**Scenario:** rider capacity is two and active count is one. Offer creation normally allows only one pending offer here, so two can exist only if capacity was lowered while offers were open.

**Protection:** each transaction locks its own order and offer, then serializes on the same rider row. Only the first transaction can update the active count from one to two.

**Expected result:** one acceptance succeeds; the other is rejected with a capacity conflict and its order proceeds to the next candidate.

### 17.4 Rider accepts after 30 seconds

**Scenario:** offer expires at `12:00:30`; acceptance arrives at `12:00:31`.

**Protection:** the acceptance condition requires `expires_at > clock_timestamp()` and status `PENDING`.

**Expected result:** HTTP conflict (`OFFER_EXPIRED` or equivalent); no assignment and no capacity increment.

### 17.5 Acceptance and expiry execute simultaneously

**Scenario:** the rider taps accept as the sweeper expires the offer.

**Protection:** both operations lock the same order, session, and offer in the same order and use conditional state transitions based on database time.

**Expected result:** exactly one terminal offer state. If expiry wins, no assignment; if valid acceptance wins before the deadline, the assignment remains active and expiry is a no-op.

### 17.6 Acceptance races with order cancellation

**Scenario:** restaurant/admin cancellation and rider acceptance occur simultaneously.

**Protection:** both paths lock the order first. The transaction that commits first determines the legal next state. If cancellation commits first, acceptance fails. If assignment commits first, the cancellation path must apply the allowed pre-pickup assignment-release transaction.

**Expected result:** no assignment for a cancelled order; no orphan assignment or leaked capacity.

### 17.7 Duplicate delivery completion

**Scenario:** delivery completion is submitted twice or retried.

**Protection:** the assignment can transition from `PICKED_UP` to `COMPLETED` only once. The rider counter is decremented only when that active-to-terminal transition succeeds.

**Expected result:** capacity released exactly once.

### 17.8 Candidate becomes full after Redis discovery

**Scenario:** Redis returns a rider with nearby fresh coordinates, but another order consumes the final slot before offer creation.

**Protection:** PostgreSQL candidate eligibility is rechecked before inserting the offer. Capacity is checked again at acceptance.

**Expected result:** the now-full rider is skipped or rejected; no over-capacity assignment.

### 17.9 Rider becomes offline after candidate discovery

**Scenario:** a rider stops sending location pings after their location has been read.

**Protection:** candidate discovery filters last-seen time; the offer window is 30 seconds, shorter than the 60-second offline threshold. The rider must still submit an authenticated acceptance request. If the rider cannot communicate, the offer naturally expires. If the location is already stale at discovery, the rider is not selected.

**Expected result:** a rider already stale at search time is never offered a new order. No cross-database atomic guarantee is claimed for a location update that becomes stale immediately after the Redis freshness snapshot.

### 17.10 Redis is unavailable

**Scenario:** dispatch worker cannot query GEO or last-seen data.

**Protection:** no candidate is inferred from stale application memory. The task fails and Celery retries it with backoff. PostgreSQL state is unchanged.

**Expected result:** no unsafe assignment; dispatch resumes when Redis recovers.

### 17.11 PostgreSQL is unavailable

**Scenario:** worker cannot read or persist authoritative state.

**Protection:** the worker does not create an offer or assignment. Queue processing retries according to the bounded transient-failure policy. The outbox event remains durable in PostgreSQL if it had already been committed; if the database itself is unavailable, no successful business transition is acknowledged.

**Expected result:** no in-memory-only assignment.

## 18. Failure handling and recovery

| Failure | Required behaviour | Recovery mechanism |
|---|---|---|
| Duplicate `ORDER_READY` task | Exit if session already has pending offer or assignment | Idempotent worker checks and constraints |
| Worker crashes before offer commit | Transaction rolls back | Queue redelivery |
| Worker crashes after offer commit | Existing pending offer remains authoritative | Duplicate job observes `OFFER_PENDING` and exits |
| Rider accepts after deadline | Reject; no assignment | Expiry sweeper advances dispatch |
| Redis unavailable | Do not create an offer from unverified location | Retry dispatch with backoff |
| Candidate is now full | Skip candidate | Continue to the next candidate in this round |
| No candidates in radius | Mark session `EXHAUSTED` and schedule retry | Radius expansion / due-session scheduler |
| Outbox event is published twice | Consumer processes idempotently | Event ID and current state checks |
| Capacity counter mismatch detected | Alert and investigate; do not silently overwrite | Logged as `dispatch.invariant_violated`; repaired by hand |

### 18.1 Bounded retry policy

Retry transient infrastructure errors (Redis timeout, temporary database connectivity, broker outage) with exponential backoff and jitter. Keep retry counts and last safe error code visible in logs/metrics. After the configured retry threshold, retain the task/session for operator visibility and periodic recovery rather than silently dropping the order.

Business outcomes such as `ORDER_ALREADY_ASSIGNED`, `OFFER_NOT_AVAILABLE`, `OFFER_EXPIRED`, or `RIDER_CAPACITY_REACHED` are not generic retryable infrastructure errors. They lead to a deterministic state transition or conflict response.

### 18.2 Reconciliation jobs

`dispatch.check_invariants` looks every minute for:

- an order with two active riders, or accepted twice;
- a rider over capacity, or whose `active_order_count` differs from their active assignments;
- an offer accepted after its deadline, or without an assignment;
- an active assignment on a closed order;
- a session that disagrees with its offer;
- a `READY` order without a session.

Anything found is logged and never repaired automatically. Overdue offers and stuck searches are handled by `dispatch.recover`.

## 19. Dispatch observability

Use structured logs with stable identifiers. Avoid logging JWTs, raw webhook signatures, phone numbers, or unnecessary customer address details.

Log events:

| Event | Fields |
|---|---|
| `dispatch.job_finished` | order_id, outcome |
| `dispatch.offer_created` | order_id, offer_id, rider_id, sequence_no, distance_m, batched_with, surge |
| `dispatch.offer_accepted`, `dispatch.offer_expired` | order_id, offer_id, rider_id |
| `dispatch.assignment_conflict` | offer_id, rider_id, code |
| `dispatch.no_candidate` | order_id, round |
| `dispatch.invariant_violated` | The broken rule |

### 19.1 Metrics

| Metric | Type | Meaning |
|---|---|---|
| `dispatch_assignment_latency_seconds` | Histogram | READY-to-assignment duration |
| `dispatch_assignment_conflict_total` | Counter | Refused accepts, by `code` |
| `riders_online_current` | Gauge | Riders online |
| `celery_queue_depth` | Gauge | Jobs waiting, by queue |
| `outbox_pending_events`, `outbox_oldest_pending_seconds` | Gauge | Events not yet published |

Do not attach order IDs, rider IDs, customer IDs, or offer IDs as Prometheus labels. Put those identifiers in structured logs and traces instead.

### 19.2 What to watch

No alerts are configured. Conditions worth watching:

- growing dispatch queue depth or queue wait time;
- READY orders remaining unassigned beyond an operational threshold;
- a sustained increase in offer expiry rate;
- a high number of exhausted sessions;
- any capacity counter mismatch;
- any active assignment uniqueness or capacity constraint violation;
- repeated Redis or PostgreSQL dispatch failures;
- a session stuck in `OFFER_PENDING` beyond its offer deadline plus recovery allowance.

Document 07, Section 19 says where to see them and what to do.

## 20. Security and authorization

### 20.1 Rider identity

For both required rider endpoints:

```http
GET /api/riders/{rider_id}/offers
POST /api/riders/{rider_id}/offers/{offer_id}/accept
```

The authenticated JWT must represent a rider, and the `{rider_id}` path value must match that rider's profile. A rider cannot retrieve or accept another rider's offers by changing the URL.

### 20.2 Offer ownership

The offer's `rider_id` must match the authenticated rider. An offer ID is not a bearer credential. Guessing or obtaining another offer UUID must not allow acceptance.

### 20.3 Order authorization

Dispatch workers operate as trusted system actors. Customer and restaurant APIs must separately enforce resource ownership. A rider may update pickup/delivery state only for an order with an active assignment to that authenticated rider.

### 20.4 Internal events

Queue payloads are internal messages, not user authorization. Workers reload the order/session state from PostgreSQL and verify the current lifecycle before acting.

## 21. API behaviour and error contract

The required endpoints are:

### 21.1 Get rider offers

```http
GET /api/riders/{rider_id}/offers
```

- Requires rider JWT.
- Path rider ID must match authenticated rider.
- Returns only `PENDING` offers whose `expires_at` is later than database time.
- Returns exactly the required fields at minimum.

Response:

```json
{
  "offers": [
    {
      "offer_id": "<offer-uuid>",
      "order_id": "<order-uuid>"
    }
  ]
}
```

### 21.2 Accept offer

```http
POST /api/riders/{rider_id}/offers/{offer_id}/accept
```

Success response:

```json
{
  "offer_id": "<offer-uuid>",
  "order_id": "<order-uuid>",
  "assignment_id": "<assignment-uuid>",
  "status": "ACCEPTED"
}
```

The API contract should use the shared error envelope defined in the architecture/API documents. Dispatch error codes:

| Code | HTTP status | Meaning |
|---|---:|---|
| `UNAUTHORIZED` | 401 | Missing or invalid rider JWT |
| `FORBIDDEN` | 403 | Caller is not the rider identified by the path |
| `OFFER_NOT_FOUND` | 404 | Offer does not exist or belongs to another rider |
| `OFFER_EXPIRED` | 409 | Offer deadline passed |
| `OFFER_NOT_AVAILABLE` | 409 | Offer is already accepted, rejected, cancelled, or otherwise not pending, or the order is no longer READY |
| `RIDER_CAPACITY_REACHED` | 409 | Rider has no remaining capacity |
| `RIDER_UNAVAILABLE` | 409 | Rider is disabled or not accepting orders |
| `ORDER_ALREADY_ASSIGNED` | 409 | Order already has an active assignment |
| `INTERNAL_ERROR` | 500 | Unexpected failure; do not expose database internals |

## 22. Database constraints relied upon by dispatch

Dispatch correctness relies on the schema from `02-database-design.md`. The critical constraints are:

1. `dispatch_sessions.order_id` is unique: one dispatch session per order.
2. `dispatch_offers(order_id, search_round, rider_id)` is unique: a rider is tried at most once per search round.
3. `dispatch_offers(order_id, sequence_no)` is unique: sequence numbers cannot collide.
4. A partial unique index on `dispatch_offers(order_id)` where status is `PENDING`: at most one pending offer per order.
5. A partial unique index on `rider_assignments(order_id)` where status is `ASSIGNED` or `PICKED_UP`: at most one active assignment per order.
6. `riders.active_order_count` has a check constraint from zero through capacity.
7. `rider_assignments` status is restricted to its supported values.
8. Foreign keys ensure offers and assignments reference real orders and riders.

These constraints are not replaced by API validation. They are required because simultaneous transactions can observe the same prior state.

## 23. Testing strategy

### 23.1 Integration tests

Run against real PostgreSQL and Redis test instances:

- order transitions to READY and creates one dispatch session plus outbox event;
- outbox publisher emits a dispatch job;
- worker discovers nearest rider from GEO and creates a pending offer;
- GET rider offers returns the correct exact response shape;
- rider accepts a valid offer and gets one assignment;
- pending offer expires and next candidate receives the offer;
- no candidate causes `EXHAUSTED` and a later retry;
- cancellation closes a pending offer/session;
- delivery completion releases capacity once;
- Redis outage does not create unsafe offers;
- worker redelivery does not duplicate offers or assignments.

### 23.2 Concurrency tests

These tests must use concurrent database transactions and real PostgreSQL locking semantics. SQLite or mocked repositories are insufficient for proving these invariants.

| Test | Setup | Expected result |
|---|---|---|
| Duplicate dispatch job | Process same order event concurrently in multiple workers | One pending offer maximum |
| Same order accept race | Submit concurrent accepts for one order | One active assignment maximum |
| Final capacity slot | Two orders accepted concurrently by same rider with one slot free | One succeeds; one capacity conflict |
| Capacity full | Rider already at configured capacity | No additional assignment |
| Accept after expiry | Expiry timestamp is in the past | No assignment; offer terminal as expired |
| Accept/expire race | Run accept and expiry transactions concurrently around deadline | Exactly one terminal offer outcome |
| Cancel/accept race | Run cancellation and accept concurrently | No assignment for cancelled order; no leaked capacity |
| Duplicate delivery | Complete same assignment concurrently twice | Counter decremented once |
| Duplicate task after commit | Redeliver task after first commit | No second offer |
| Offer not answered | Run the sweeper after the deadline | Offer expires and dispatch progresses |
| Rider counter consistency | Create/complete/cancel assignments under concurrent load | Counter equals active assignment count |
| Offer uniqueness | Attempt duplicate rider/order offer inserts | Unique constraint rejects duplicate |
| Offer spreading | Two workers offer different orders to a rider with one free slot | One pending offer; the other order goes to the next rider |
| Re-offer | Only nearby rider lets an offer expire | The order is offered to them again in the next round |

### 23.3 Evaluation workload

The required evaluation workload is 100 riders and 300 orders over two minutes. The test should drive the full dispatch path rather than inserting assignments directly:

1. Create test actors using `/api/eval/actors`.
2. Send fresh location pings for all 100 riders.
3. Create and pay for test orders using the required flow.
4. Mark orders READY through the restaurant API.
5. Allow the outbox publisher and dispatch workers to create offers.
6. Simulate rider acceptance and offer timeouts.
7. Query assignments and rider counters from PostgreSQL.
8. Assert all core invariants.

Required assertions:

```text
Active assignments per order <= 1
Active assignments per rider <= rider.capacity
Accepted offer count per order <= 1
Expired offers accepted = 0
Duplicate active offers per order = 0
Capacity counter mismatches = 0
```

`scripts/simulator.py` does this and reports orders delivered, orders given to two riders, the most orders one rider held, the times from ready to offered and to assigned, offers ignored, and request times.

## 24. Configuration reference

| Variable | Default | Notes |
|---|---:|---|
| `DISPATCH_INITIAL_RADIUS_M` | `3000` | Initial candidate radius; configurable assumption |
| `DISPATCH_MAX_RADIUS_M` | `8000` | Maximum expansion radius; configurable assumption |
| `DISPATCH_RADIUS_EXPANSION_FACTOR` | `1.5` | Growth of the radius at each step |
| `DISPATCH_OFFER_TIMEOUT_SECONDS` | `30` | Required by problem statement |
| `RIDER_OFFLINE_SECONDS` | `60` | Required by problem statement |
| `DISPATCH_NO_CANDIDATE_RETRY_SECONDS` | `5` | Retry interval; tune in tests |
| `DISPATCH_CANDIDATE_BATCH_SIZE` | `100` | Batch size |
| `DISPATCH_MAX_TASK_RETRIES` | `8` | Bounded infrastructure retry count |
| `DISPATCH_RETRY_BASE_SECONDS` | `1` | Backoff base |
| `DISPATCH_RETRY_MAX_SECONDS` | `60` | Backoff cap |
| `DISPATCH_BATCHING_ENABLED` | `true` | Two orders on one route |
| `DISPATCH_BATCH_MAX_DETOUR_M` | `1000` | Extra travel allowed for the later customer |
| `DISPATCH_SURGE_ENABLED` | `true` | Wider search when riders are short |
| `DISPATCH_SURGE_MIN_WAITING` | `5` | Waiting orders that can start a surge |
| `DISPATCH_SURGE_MAX_RADIUS_M` | `12000` | Maximum radius during a surge |

All durations and radii must be validated at application startup. Values mandated by the evaluator must not be accidentally overridden in the deployment environment.

## 25. Decisions and trade-offs

| Decision | Chosen approach | Reason |
|---|---|---|
| Candidate discovery | Redis GEO + last-seen filter | Efficient proximity lookup and high-frequency location updates |
| Assignment authority | PostgreSQL | Transactional state, constraints, and locking |
| Offer strategy | Sequential | Matches brief; one pending offer per order |
| Offer window | 30 seconds | Explicit requirement |
| Capacity reservation | Counter changes on acceptance; pending offers counted when offering | Avoids piling a burst onto the nearest rider; rechecked atomically |
| Capacity counter | Transactionally maintained denormalized counter | Fast eligibility check with assignment history retained |
| Worker delivery | At-least-once with idempotent handlers | Realistic queue reliability model |
| Timeout scheduling | Database sweeper every second | Simple, fast enough, and survives restarts |
| Candidate retry | Once per search round, again in later rounds | Tries everyone nearby first without permanently stranding an order |
| No-candidate handling | `EXHAUSTED` plus scheduled retry/radius expansion | READY order remains recoverable |
| Isolation | READ COMMITTED plus explicit locks/constraints | Targeted concurrency control without global serializable overhead |

### 25.1 Known trade-offs

- An unanswered offer blocks one of the rider's slots until it expires, so a rider who ignores offers receives fewer of them for up to 30 seconds. This is preferable to stacking more orders behind an unresponsive rider.
- A rider who ignored an order can be offered it again once every other nearby rider has been tried.
- Redis GEO and the last-seen index are snapshots. A rider may move or go offline immediately after discovery. The short offer window and fresh-ping rule reduce this risk; the database still protects all assignment invariants.
- Sequential offers can increase dispatch latency when riders do not respond. The 30-second wait is specified by the problem.
- Straight-line pickup proximity does not equal road travel time. V1 ranks by geographic distance; it does not use road routes.

## Appendix A. Dispatch invariants at a glance

These invariants should be visible in code comments, tests, and operational runbooks:

```text
I1. An order has at most one dispatch session.
I2. An order has at most one PENDING offer.
I3. An order has at most one active assignment.
I4. A rider's active assignment count never exceeds capacity.
I5. active_order_count + unexpired pending offers never exceeds capacity when an offer is created.
I6. An offer can transition from PENDING to exactly one terminal state.
I7. An offer can be accepted only when expires_at > PostgreSQL clock_timestamp().
I8. An assignment and its capacity increment commit atomically.
I9. Assignment completion/cancellation and capacity release occur exactly once.
I10. A rider is not offered the same order more than once per search round.
I11. Redis candidate data never overrides PostgreSQL eligibility or assignment state.
I12. Duplicate queue delivery cannot create duplicate business effects.
```

## Appendix B. Walkthrough answers

### How do you prevent double assignment?

We lock the order row during acceptance, validate that no active assignment exists, then create the assignment inside the same transaction that changes the offer to `ACCEPTED` and increments rider capacity. A partial unique index permits at most one active assignment per order. Concurrent attempts serialize on the order row; the database index is the final safety net.

### What happens when a rider accepts after the timeout?

The acceptance transaction checks that the offer is still `PENDING` and `expires_at > clock_timestamp()` using PostgreSQL time. If the deadline has passed, the acceptance returns a conflict and does not create an assignment or consume capacity. The late request itself, or the sweeper if it came first, marks the offer `EXPIRED` and restarts the search.

### How do you prevent a rider from exceeding capacity?

Every assignment acceptance locks the rider row and checks `active_order_count < capacity`. The transaction inserts the assignment and increments the counter together. All operations that release capacity lock the same rider row and decrement only when an active assignment successfully transitions to a terminal state. A database check constraint prevents the counter from exceeding capacity.

### Why use Redis GEO if PostgreSQL is authoritative?

The nearest-rider query is location-intensive and uses rapidly changing coordinates. Redis GEO efficiently discovers nearby candidates. PostgreSQL remains authoritative for durable rider eligibility, offer history, capacity, and assignment. GEO results are candidates, never assignment permission.

### Why not do dispatch in the READY HTTP request?

Rider search, offer delivery, the 30-second response window, and retries can be slow or fail independently. The restaurant request should commit READY plus an outbox event and return. Background workers perform dispatch asynchronously, and the outbox/sweeper model makes the work recoverable.

---

**End of document.**
