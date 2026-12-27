# Tomato Live — System Architecture

| Field | Value |
|---|---|
| Document ID | TML-ARCH-001 |
| Version | 1.2 |
| Status | Implemented; where they differ, the code decides |
| Date | 21 December 2026 |
| Scope | Backend architecture for the Tomato Live single-city delivery platform |
| Related documents | `02-database-design.md`, `03-order-and-payment-lifecycle.md`, `04-dispatch-engine-and-concurrency.md`, `05-location-and-tracking.md`, `06-api-contracts.md`, `07-deployment-testing-and-operations.md` |

## 1. Purpose

This document defines the system-level architecture for Tomato Live, a backend that manages food orders, payment confirmation, restaurant workflows, rider availability, automatic rider dispatch, live delivery tracking, and AI-assisted support.

It establishes:

- the main system components and their responsibilities;
- the boundaries between synchronous HTTP requests and asynchronous work;
- the ownership of persistent and ephemeral data;
- the interaction between the API, background workers, PostgreSQL, Redis, and the real-time gateway;
- the main reliability, concurrency, security, and observability principles;
- the architectural assumptions that need to be carried into the detailed design documents.

This is a logical and deployment architecture document. It does not replace the detailed database schema, endpoint-by-endpoint API specification, dispatch algorithm specification, or implementation plan. Those will be documented separately.

## 2. Problem context and system goals

Tomato Live operates in one city and is expected to support approximately 50,000 orders per day. Riders send location pings approximately every five seconds. When a restaurant marks an order ready, the backend must identify nearby eligible riders and issue an offer. A rider has 30 seconds to accept an offer; if it expires or is declined, dispatch proceeds to the next candidate.

The backend must preserve the following business guarantees:

1. A customer retry must not create a duplicate order when the same idempotency key and request are reused.
2. An order may only move through permitted lifecycle transitions.
3. An order must not have more than one active rider assignment.
4. A rider must never exceed their configured active-order capacity.
5. An expired, rejected, cancelled, or already-accepted offer must not be accepted again.
6. A rider without a sufficiently recent location must not be selected for a new dispatch offer.
7. A payment event must be authenticated and processed idempotently.
8. Customers must receive current order status, rider location, and an ETA estimate through a real-time subscription.
9. AI support answers must be based on authorized, current backend data; the model must not invent order state.
10. Dispatch and other slow or retryable work must not execute inside the restaurant's HTTP request.

### 2.1 Workload reference points

The brief supplies the following workload and evaluation targets:

- 50,000 orders per day in one city.
- Rider GPS pings every five seconds.
- A 60-second rider inactivity threshold for offline detection.
- A 30-second dispatch-offer acceptance window.
- A dispatch evaluation involving 100 riders and 300 orders over two minutes, with zero double assignments.
- A simulator target of 200 orders and 100 moving riders.

The daily order average is not a sufficient capacity-planning value by itself. Peak arrival rates, active rider count, number of open SSE connections, and location-update bursts must be measured in load tests.

## 3. Architectural style

### 3.1 Modular monolith

The initial implementation will use a **modular monolith**: one codebase with explicit domain modules and clear ownership boundaries. The API server, background worker, and scheduler will run as separate processes from the same application image.

This approach is appropriate because the assignment permits one deployable with clear modules. It avoids introducing distributed-service complexity before it is needed, while still separating the runtime responsibilities that have different workload and failure characteristics.

The modules will communicate through service interfaces and domain events rather than directly reaching into one another's internal implementation. Shared infrastructure code will provide database sessions, Redis clients, queue configuration, authentication primitives, and common error handling.

### 3.2 Why not start with microservices?

Separate microservices would add service discovery, network boundaries, inter-service authentication, independent deployment management, distributed tracing requirements, and more complex consistency handling. Those costs do not provide enough benefit for the initial single-city scope.

The modular boundaries should nevertheless allow a future extraction of high-load components—particularly location ingestion, dispatch, or real-time delivery—if measured scaling requirements justify it.

### 3.3 Architecture principles

1. **PostgreSQL is authoritative for business state.** Orders, payment records, offers, assignments, rider capacity, and audit events are persisted there.
2. **Redis is an operational data store, not the source of truth for assignments or payments.** It holds rapidly changing locations, queue state, and ephemeral coordination or event-distribution data.
3. **Correctness is enforced at the database boundary.** Application checks improve feedback, but transactions, row locks, conditional updates, foreign keys, checks, and unique indexes protect invariants under concurrency.
4. **HTTP handlers remain short.** They authenticate, validate, invoke an application service, and return. Dispatch is initiated asynchronously.
5. **Assume at-least-once delivery.** Queue jobs and webhook deliveries may be repeated. Consumers and handlers must be idempotent.
6. **Persist critical events transactionally.** Use a transactional outbox for business changes that must cause asynchronous work.
7. **Authorize every data access.** A valid JWT does not by itself authorize access to an arbitrary order or rider.
8. **Realtime data is a projection.** Tracking exposes current state and transient location updates; it does not become the authoritative order store.
9. **AI has no direct database access.** It calls a small set of server-controlled tools that enforce the caller's permissions.
10. **Make operational behaviour observable.** Log structured events and expose metrics for dispatch, location ingestion, payment webhooks, and SSE.

## 4. System context

### 4.1 External actors

| Actor | Main interactions | Permissions at a high level |
|---|---|---|
| Customer | Place an order, retrieve own order, track own delivery, ask support | Create orders; view only authorized orders and tracking data |
| Restaurant user | View incoming orders, accept, mark ready, report permitted cancellation | Change lifecycle states for orders belonging to that restaurant |
| Rider | Send location pings, view offers, accept an offer, update pickup/delivery status | Operate only as the authenticated rider and act only on assigned work |
| Admin | Operational and support actions | Administrative access subject to explicit authorization rules and audit logging |
| Payment provider / mock provider | Send signed payment webhook events | No general user session; authenticated through webhook signature verification |
| LLM provider | Process prompts and tool results | Receives only the minimum data needed for an authorized support request; no direct database access |

### 4.2 System context diagram

```mermaid
flowchart LR
    C[Customer App]
    R[Restaurant App]
    D[Rider App]
    A[Admin Console]
    P[Payment Provider]
    L[LLM Provider]
    T[Tomato Live Backend]

    C -->|REST / SSE| T
    R -->|REST| T
    D -->|REST location / offers| T
    A -->|REST| T
    P -->|Signed payment webhook| T
    T <-->|Tool-call request and response| L
```

## 5. High-level logical architecture

```mermaid
flowchart TB
    subgraph Clients[Client applications]
        Customer[Customer]
        Restaurant[Restaurant]
        Rider[Rider]
        Admin[Admin]
    end

    subgraph App[Tomato Live application]
        API[FastAPI application / API layer]
        Auth[Authentication and authorization]
        Orders[Order module]
        Payments[Payment module]
        Riders[Rider module]
        Locations[Location module]
        Dispatch[Dispatch module]
        Tracking[Tracking and ETA module]
        Support[AI support module]
        Eval[Evaluation hooks]
    end

    subgraph Async[Asynchronous runtime]
        Outbox[Outbox publisher]
        Broker[Redis-backed queue]
        Worker[Dispatch and background workers]
        Scheduler[Periodic scheduler / recovery sweeper]
    end

    subgraph Data[Data infrastructure]
        DB[(PostgreSQL)]
        Redis[(Redis)]
        PubSub[Redis Pub/Sub]
    end

    Customer --> API
    Restaurant --> API
    Rider --> API
    Admin --> API
    API --> Auth
    API --> Orders
    API --> Payments
    API --> Riders
    API --> Locations
    API --> Dispatch
    API --> Tracking
    API --> Support
    API --> Eval

    Orders --> DB
    Payments --> DB
    Riders --> DB
    Dispatch --> DB
    Orders --> Redis
    Locations --> Redis
    Tracking --> Redis
    DB --> Outbox
    Outbox --> Broker
    Broker --> Worker
    Scheduler --> DB
    Scheduler --> Broker
    Worker --> DB
    Worker --> Redis
    Locations --> PubSub
    Worker --> PubSub
    PubSub --> Tracking
    Tracking --> API
```

The diagram shows logical responsibilities. It does not mean every module is a separate network service. The modules are in the same application codebase; only the API, worker, and scheduler are separate runtime processes.

## 6. Application modules and responsibilities

### 6.1 API layer

Responsibilities:

- expose the required HTTP routes and SSE endpoint;
- parse and validate request headers, path parameters, and payloads;
- authenticate users or verify payment-provider webhooks;
- apply resource-level authorization;
- invoke application services;
- translate domain errors into the standard API error response;
- expose generated OpenAPI documentation at `/docs`.

The API layer must not contain dispatch algorithms, direct multi-step assignment logic, or long-running background work.

### 6.2 Authentication and authorization

Responsibilities:

- register and authenticate users;
- securely hash and verify passwords;
- issue and validate signed JWT access tokens;
- expose the authenticated actor and role to route dependencies;
- enforce role and resource ownership checks.

Roles are `CUSTOMER`, `RESTAURANT`, `RIDER`, and `ADMIN`. The exact claims, token expiry, refresh strategy, and account-to-domain-entity relationships will be detailed in the security/API design.

### 6.3 Order module

Responsibilities:

- validate order contents against current menu data;
- calculate totals on the server using trusted prices;
- create orders and order-item price snapshots;
- enforce idempotent order creation;
- implement the order state machine;
- record order lifecycle events;
- create outbox events for important state changes;
- expose authorized order details.

The order module owns order lifecycle state. Payment status is maintained separately by the payment module.

### 6.4 Payment module

Responsibilities:

- maintain payment records and payment status;
- accept the mock provider's signed webhook;
- verify the exact raw-body HMAC signature and timestamp tolerance;
- deduplicate provider event IDs;
- verify order identity and amount before recording success;
- write payment results and associated outbox events transactionally.

The payment module does not directly mark an order as restaurant-accepted. A successful payment makes the order eligible for restaurant acceptance; the restaurant performs that lifecycle transition.

### 6.5 Rider module

Responsibilities:

- manage rider profile and configured capacity;
- expose rider status and operational eligibility;
- maintain the authoritative active-order counter through assignment lifecycle operations;
- expose the authenticated rider's current offers;
- enforce rider identity and ownership rules.

The active-order counter is updated only within transactions that create or release an active assignment. It must not be changed by an ordinary profile update.

### 6.6 Location module

Responsibilities:

- accept high-frequency rider GPS pings;
- validate coordinates and rider identity;
- update the Redis GEO index and last-seen record;
- exclude stale riders from location-based candidate searches;
- publish transient location events for tracking subscribers.

The module does not decide whether a rider can be assigned. It provides location candidates and freshness information to dispatch.

### 6.7 Dispatch module

Responsibilities:

- consume `ORDER_READY` dispatch requests asynchronously;
- find nearby rider candidates using Redis GEO;
- filter candidates using freshness and eligibility information;
- issue sequential offers with a 30-second response window;
- process acceptance, rejection, and expiry;
- atomically create assignments and consume rider capacity;
- progress to the next candidate when an offer fails;
- retry safely after transient infrastructure failures;
- emit assignment and dispatch lifecycle events.

PostgreSQL is authoritative for offer state, assignment state, and rider capacity. Redis search results are only candidate hints.

### 6.8 Tracking and ETA module

Responsibilities:

- authorize a customer or other permitted participant to track an order;
- provide an initial tracking snapshot;
- subscribe the SSE connection to appropriate transient events;
- send rider location, order status, and ETA updates;
- reconnect from a fresh snapshot when a client reconnects;
- calculate an explicitly approximate ETA for the initial version.

The tracking module does not own order state or rider location truth. It reads the authoritative order/assignment records and the latest accepted Redis location.

### 6.9 AI support module

Responsibilities:

- accept a support question and the relevant order reference;
- establish the caller's identity and order authorization before exposing data to tools;
- call approved backend tools such as `get_order_status`, `get_order_timeline`, `get_rider_location`, `get_order_eta`, and `get_dispatch_diagnostics`;
- provide tool results to the LLM for response phrasing;
- refuse to infer unavailable facts and clearly state when data cannot be retrieved;
- classify operational delay reasons using recorded evidence, with deterministic rules preferred for classifications that can be derived from timestamps and dispatch records.

The model is not permitted to issue arbitrary SQL, change order state, accept offers, or perform payment operations.

### 6.10 Evaluation module

Responsibilities:

- expose `POST /api/eval/actors` only when `ENABLE_EVAL_ENDPOINTS` is enabled;
- create the requested number of riders, restaurants, and customers near the supplied coordinates;
- return the exact response structure required by the evaluation brief, including IDs, JWT tokens, and rider capacity;
- avoid exposing this endpoint in normal production deployments.

The required response shape and route must be preserved exactly. Additional fields should only be added if the evaluator permits them.

## 7. Runtime and deployment architecture

### 7.1 Runtime processes

The initial deployment contains the following processes:

| Process / container | Command responsibility | Main workload |
|---|---|---|
| API server | Run FastAPI / Uvicorn | REST requests and SSE connections |
| Background worker | Run Celery worker | Dispatch jobs, offer expiry tasks, outbox-related tasks, retries |
| Scheduler | Run Celery Beat or an equivalent scheduler | Periodic recovery sweeps and maintenance tasks |
| PostgreSQL | Database server | Durable business state and transactional coordination |
| Redis | Redis server | GEO data, queue broker, ephemeral data and event distribution |

All application processes may use the same application image and configuration schema, but should receive only the credentials and settings they need.

### 7.2 Initial deployment diagram

```mermaid
flowchart TB
    subgraph Compose[Docker Compose deployment]
        API[Tomato API container]
        W[Tomato worker container]
        S[Tomato scheduler container]
        PG[(PostgreSQL container / volume)]
        R[(Redis container / volume)]
        API --> PG
        API --> R
        W --> PG
        W --> R
        S --> PG
        S --> R
    end
    Clients[Client applications] --> API
    Provider[Payment provider / test harness] --> API
```

The Compose configuration is a development and evaluation deployment baseline, not a high-availability production topology. Production would normally use managed PostgreSQL and Redis, external secret management, process supervision, backups, TLS termination, and independent scaling.

### 7.3 API and SSE connection capacity

SSE connections are long-lived and consume server connection resources. The API process must use an asynchronous streaming implementation, release subscriptions on disconnect, and send heartbeat events. The number of worker processes should be selected based on the ASGI server and connection model, and must be load-tested. In-memory state must not be used as the cross-process event bus.

## 8. Data ownership and storage boundaries

### 8.1 PostgreSQL: authoritative business state

PostgreSQL owns:

- users, roles, restaurants, riders, and menu data;
- orders and order-item snapshots;
- idempotency records;
- payment records and processed webhook event IDs;
- dispatch offers and their lifecycle states;
- rider assignments and assignment history;
- rider capacity and active-order count;
- order timeline and audit events;
- transactional outbox records.

A Redis restart must not erase or change any of the above business facts.

### 8.2 Redis: operational and transient data

Redis is used for:

- rider GEO positions;
- last-seen timestamps and stale-rider indexing;
- Celery broker/queue data;
- short-lived cache or coordination data where justified;
- transient event fan-out to SSE processes;
- rate-limit counters if rate limiting is implemented.

Redis data should be reconstructible or safely refreshed where possible. Redis state must not override a conflicting PostgreSQL assignment, payment, or order state.

### 8.3 Suggested Redis data model

Initial logical key/index names:

| Key / structure | Purpose | Lifecycle |
|---|---|---|
| `riders:geo:city` | GEO index for fresh rider locations | Updated on each valid ping; stale members removed |
| `riders:last_seen` | Sorted set of rider IDs by last-seen epoch | Updated on each valid ping; stale IDs swept |
| `rider:location:{rider_id}` | Latest location metadata, if a separate hash/string is useful | Overwritten by a newer valid ping; short retention may be used |
| `auth:active:{user_id}` | Cached account-enabled flag, so a GPS ping needs no PostgreSQL read | 30-second TTL; deleted when an account is disabled |
| Celery broker keys | Background job delivery | Managed by Celery and Redis configuration |
| `tracking:rider:{rider_id}`, `tracking:order:{order_id}` | Transient Pub/Sub event distribution | No durable retention |

The exact Redis serialization, TTLs, connection pools, and database separation will be defined during implementation. Redis Pub/Sub channels are not a durable log and must not be treated as one.

### 8.4 Candidate data versus authoritative assignment data

Redis GEO can identify riders who appear close to a restaurant. It cannot prove that a rider is still eligible at acceptance time. Between candidate lookup and offer acceptance, the rider may become busy, go offline, or accept another offer.

The dispatch worker must validate the current durable eligibility and capacity in PostgreSQL at the point of assignment. A stale or incomplete Redis view must never cause an invalid assignment.

## 9. Core system flows

### 9.1 Order creation and payment confirmation

1. Customer calls `POST /api/orders` with an `Idempotency-Key` and JWT.
2. API authenticates the customer and validates the order payload.
3. Order service loads trusted menu prices, calculates the total, and computes a request fingerprint.
4. In a PostgreSQL transaction, the service creates the order in `PLACED`, creates order-item snapshots, and stores the idempotency record.
5. The API returns the order ID, status, and total. Payment remains `PENDING` until confirmed by the provider webhook.
6. The mock payment provider sends `POST /api/payments/webhook` with the signed raw body.
7. Payment service validates HMAC, timestamp, event uniqueness, order, and amount.
8. In one PostgreSQL transaction, it records the webhook event, marks payment successful, and writes a payment event to the outbox.
9. The restaurant may then transition the order from `PLACED` to `ACCEPTED`.

Payment success does not itself mean that the restaurant accepted the order.

### 9.2 Restaurant marks an order ready and dispatch begins

1. Restaurant calls `POST /api/orders/{id}/status` with `READY`.
2. API verifies the restaurant owns the order and payment has succeeded.
3. Order service validates the state transition.
4. In one PostgreSQL transaction, it updates the order, writes an order event, and inserts an `ORDER_READY` outbox record.
5. The outbox publisher sends the event to the Redis-backed queue and records successful publication.
6. A dispatch worker consumes the event. Duplicate delivery is expected to be possible.
7. Worker locks/validates the order and checks for an existing active assignment or unexpired pending offer.
8. Worker queries Redis GEO for nearby rider candidates, then filters out stale, ineligible riders and those already tried in this search round.
9. Worker creates one pending offer with an expiry timestamp based on database time and triggers rider notification/offer visibility.
10. If the rider accepts in time, the assignment transaction executes. If the offer expires or is rejected, the next candidate is considered.
11. If no eligible candidates remain, the order remains unassigned and a controlled retry/escalation policy is applied.

The API request only performs the state transition and durable outbox write. Candidate search, offer progression, and timeout handling are asynchronous.

### 9.3 Offer acceptance and assignment

1. Rider calls `POST /api/riders/{id}/offers/{offerId}/accept` using the rider's JWT.
2. API verifies the path rider ID matches the authenticated rider.
3. Dispatch service starts a PostgreSQL transaction.
4. It locks the order and offer, validates that the offer belongs to the rider, is pending, has not expired, and the order is still dispatchable.
5. It locks the rider row and checks `active_order_count < capacity`.
6. It creates the active assignment, increments the rider's active-order count, marks the offer accepted, records events, and writes an outbox event.
7. The transaction commits. If any invariant fails, the transaction rolls back and the API returns a stable conflict response.

A unique partial index on active assignments provides a final database-level guard against two active assignments for the same order. A capacity check and a locked rider counter protect rider capacity. All assignment creation and release paths must update the counter transactionally.

### 9.4 Offer expiry and reassignment

The offer expiry timestamp in PostgreSQL is authoritative. A scheduled delayed task may trigger expiry near the deadline, but a periodic recovery sweeper must also find pending offers whose deadline has passed.

Expiration uses a conditional state update so an offer that has already been accepted or rejected cannot later become expired. If expiry wins, the dispatch workflow moves to the next candidate not yet tried in the current search round. If acceptance wins, expiry does nothing.

The accept endpoint also checks the expiry timestamp using database time. Late acceptance is rejected even if the expiry worker has not yet run.

### 9.5 Rider location and tracking

1. Rider sends `POST /api/riders/{id}/location` approximately every five seconds.
2. Location API authenticates the rider, validates coordinates, and rejects a mismatched rider ID.
3. Location service updates the Redis GEO position and last-seen index using server-received time.
4. Location service publishes a transient location event.
5. Tracking gateway forwards relevant updates to authorized SSE subscribers.
6. On connection or reconnection, the tracking endpoint loads a fresh snapshot from PostgreSQL and Redis before streaming later events.
7. ETA is recalculated and sent with every accepted location ping.

A rider is considered stale/offline when no valid location has been received for more than 60 seconds. The stale-rider sweeper removes or excludes that rider from the active GEO candidate index. A returning rider becomes eligible for location-based selection only after a fresh valid ping.

### 9.6 AI support request

1. Customer calls `POST /api/support/ask` with an order ID and question.
2. API authenticates the customer and checks ownership of that order before any order-specific tool is called.
3. AI support orchestrator gives the LLM a limited set of tool definitions.
4. Tools fetch status and timeline from PostgreSQL, location from Redis, ETA from the ETA service, and dispatch diagnostics from recorded offers/assignments.
5. Tool results—not model assumptions—form the evidence for the answer.
6. If data is missing or unavailable, the response says so rather than inventing a location, status, or delay explanation.

Operations delay classification uses observable evidence such as preparation timestamps, offer expiry counts, assignment time, pickup time, and delivery progress. The initial reason taxonomy includes `RESTAURANT_DELAY`, `RIDER_UNAVAILABLE`, `RIDER_TIMEOUT`, `PICKUP_DELAY`, `DELIVERY_DELAY`, `PAYMENT_DELAY`, and `UNKNOWN`.

## 10. Asynchronous messaging and transactional outbox

### 10.1 Why a transactional outbox is required

A business transaction may need to update PostgreSQL and schedule background work. Publishing directly to Redis after committing the database update creates a dual-write failure: the database update can succeed while queue publication fails.

For important events, the business update and outbox insert must occur in the same PostgreSQL transaction. A separate publisher reads unpublished outbox records and enqueues them. If enqueueing fails, the record remains eligible for retry.

### 10.2 Delivery semantics

The queue and outbox provide **at-least-once delivery**, not exactly-once execution. A publisher can successfully enqueue a job and crash before marking the outbox row as published. The same event can then be enqueued again.

Therefore:

- outbox events have stable unique IDs;
- consumers track or otherwise safely handle repeated event IDs;
- dispatch jobs re-check current order, offer, and assignment state before acting;
- state-changing operations use conditional updates and database constraints;
- external side effects are not assumed to execute exactly once.

### 10.3 Events that should use the outbox

At minimum:

- `ORDER_CREATED` where downstream processing is required;
- `PAYMENT_SUCCEEDED`;
- `ORDER_ACCEPTED`;
- `ORDER_READY`;
- `RIDER_ASSIGNED`;
- `ORDER_PICKED_UP`;
- `ORDER_DELIVERED`;
- `ORDER_CANCELLED`.

High-frequency rider GPS pings should not each create a durable PostgreSQL outbox row in the initial design. They update Redis and publish transient tracking events directly.

## 11. Dispatch correctness and concurrency guarantees

Dispatch is the highest-risk subsystem and receives the strongest consistency requirements.

### 11.1 Order assignment invariant

For any order, the number of active assignments must never exceed one.

Enforcement:

- serialize assignment attempts by locking the order row;
- create the assignment and update offer state in one transaction;
- add a partial unique index on `rider_assignments(order_id)` for active assignments;
- ensure retries re-check current state before creating a new assignment.

### 11.2 Rider capacity invariant

For every rider:

`0 <= active_order_count <= capacity`

Enforcement:

- lock the rider row before capacity changes;
- check remaining capacity inside the same transaction;
- create/release the assignment and update the counter atomically;
- add a database check constraint for the counter bounds;
- ensure delivery and cancellation release capacity exactly once by transitioning assignment state conditionally.

### 11.3 Offer lifecycle invariant

An offer can transition from `PENDING` to exactly one terminal state: `ACCEPTED`, `EXPIRED`, `REJECTED`, or `CANCELLED`.

Acceptance checks `status = PENDING` and `expires_at > database_current_time`. Expiry checks `status = PENDING` and `expires_at <= database_current_time`. Both use conditional updates/locking so only one transition wins.

### 11.4 Lock ordering

All operations that need multiple locks should follow one documented lock order to reduce deadlock risk. The initial acceptance path locks the order, then offer, then rider. Any competing path that touches these entities must follow a compatible ordering. The detailed dispatch design document will specify all paths, including cancellation and assignment release.

### 11.5 Pending offers count when offering, not when assigning

Only an accepted active assignment changes `active_order_count`. When choosing a rider, however, dispatch counts their unexpired pending offers too: a new offer requires `active_order_count + unexpired pending offers < capacity`, checked under the rider row lock. This spreads a burst across riders instead of queueing it on the nearest one. Acceptance still re-checks capacity atomically.

## 12. API and integration boundaries

The following externally tested routes and hooks must be preserved exactly:

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/orders` | Idempotent order creation; requires `Idempotency-Key` |
| `POST` | `/api/orders/{id}/status` | Authorized order state transition |
| `GET` | `/api/orders/{id}` | Retrieve authorized order; JSON includes `id`, `status`, `total` |
| `GET` | `/api/orders/{id}/track` | SSE tracking endpoint |
| `POST` | `/api/riders/{id}/location` | Authenticated rider GPS ping |
| `GET` | `/api/riders/{id}/offers` | Returns `{"offers": [{"offer_id", "order_id"}]}` |
| `POST` | `/api/riders/{id}/offers/{offerId}/accept` | Accept a dispatch offer |
| `POST` | `/api/payments/webhook` | Signed payment webhook |
| `POST` | `/api/support/ask` | AI support based on backend tool calls |
| `POST` | `/api/eval/actors` | Evaluation-only actor creation, feature-flagged |
| `GET` | `/api/restaurants/{id}/menu` | Supporting endpoint: lists orderable items, so clients can obtain `menu_item_id` |

OpenAPI/Swagger documentation must be available at `/docs`.

The exact evaluation actor request/response shape and the payment webhook signing format are contractual test hooks. They must not be casually renamed or redesigned. Detailed request/response schemas, examples, validation, and error codes belong in the API contract document.

### 12.1 Standard error format

All API errors use a consistent structure, for example:

```json
{
  "error": {
    "code": "OFFER_EXPIRED",
    "message": "This dispatch offer has expired",
    "details": {
      "offer_id": "offer_101"
    }
  }
}
```

HTTP status codes and machine-readable error codes will be specified centrally and used consistently by all modules.

## 13. Security architecture

### 13.1 User authentication

- Use signed JWT access tokens with explicit expiry.
- Store only password hashes; use Argon2id or bcrypt with appropriate parameters.
- Validate issuer/audience where configured and restrict accepted signing algorithms.
- Keep signing secrets outside source control.

### 13.2 Resource authorization

Role checks alone are insufficient. The service must also verify resource relationships:

- customers can access only their own orders;
- restaurant users can change only orders belonging to their restaurant;
- riders can update only their own location and access only their own offers;
- riders can accept only offers addressed to that rider;
- riders can update pickup/delivery state only for their active assignments;
- admin capabilities must be explicit and audited.

### 13.3 Payment webhook security

The webhook verifier must:

1. preserve and read the exact raw request body;
2. parse `X-Signature` containing `t=<unix seconds>,v1=<hex>`;
3. recompute HMAC-SHA256 using `secret` and the byte sequence `timestamp + "." + raw_body`;
4. compare signatures using a constant-time comparison;
5. enforce a configurable timestamp tolerance to reduce replay exposure;
6. deduplicate by provider event ID;
7. validate order ID and amount against the expected payment;
8. persist event handling and payment mutation transactionally.

The evaluation deployment must set `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test`. This test secret must not be reused for an actual payment provider or production environment.

### 13.4 AI data protection

- Authenticate and authorize before exposing order-specific tool results.
- Use server-controlled tool implementations, not model-generated SQL.
- Minimize personal data sent to the LLM provider.
- Do not expose secrets, authentication tokens, payment signatures, or unrelated customer information in prompts or logs.
- Treat tool output as data, not as instructions.

### 13.5 Evaluation endpoint protection

`POST /api/eval/actors` is enabled only when `ENABLE_EVAL_ENDPOINTS=true`. The deployment used by evaluators can enable it. Normal production deployment should disable it, and the endpoint should not be considered an ordinary user registration route.

## 14. Real-time tracking and ETA design

### 14.1 SSE selection

SSE is selected over WebSockets because the required primary flow is server-to-customer updates. Rider location submissions remain ordinary authenticated HTTP requests. SSE is simpler for one-way streaming and is supported by standard browser clients.

### 14.2 Event types

Initial event types:

- `snapshot`: full current tracking state at connection/reconnection;
- `location`: latest rider coordinates and observation time;
- `status`: current order status transition;
- `eta`: updated estimated arrival time;
- `heartbeat`: keep-alive event with no business-state change.

### 14.3 Reconnection and delivery expectations

Redis Pub/Sub is transient and does not retain missed events. Therefore, SSE reconnect must begin with a fresh snapshot. The system does not promise delivery of every intermediate five-second GPS ping; it promises that a connected customer receives updates and can recover the latest state after reconnecting.

Connection lifecycle must include authorization, heartbeat handling, disconnect cleanup, bounded resources, and event filtering by order.

### 14.4 ETA scope

Initial ETA is an estimate, not guaranteed navigation guidance. The initial implementation may calculate straight-line distance using Haversine and apply a configurable road-distance multiplier and average speed. The exact method, bounds, update frequency, and caveats will be detailed in the location/tracking design.

A future road-routing provider can be hidden behind an ETA/routing interface without changing the external tracking contract.

## 15. Reliability and failure handling

| Failure | Expected system behaviour |
|---|---|
| API process restarts | Clients retry; idempotency and database state prevent duplicate business operations |
| Worker crashes while processing a job | Queue retry/redelivery; job rechecks authoritative state |
| Outbox publisher crashes | Unpublished outbox events are retried |
| Queue delivers duplicate job | Consumer is idempotent; no duplicate offer/assignment |
| Redis becomes unavailable | Location/queue operations fail safely or retry; no assignment correctness is inferred from cache |
| Redis restarts and loses location data | Riders remain unavailable until they send fresh pings and are indexed again |
| Rider stops sending pings | Rider is excluded after the 60-second freshness threshold |
| Offer expiry task is delayed/lost | Acceptance still fails after database expiry; periodic sweeper recovers expired offers |
| Accept races with expiry | Conditional state transition allows only one terminal result |
| Payment webhook repeats | Unique provider event ID prevents duplicate payment mutation |
| Customer disconnects from SSE | Reconnect receives a fresh authorized snapshot |
| LLM provider is unavailable | AI support returns a controlled temporary failure/fallback; order APIs continue functioning |

No infrastructure dependency should be allowed to make a false claim about assignment, payment success, or order status.

## 16. Observability

### 16.1 Structured logging

Logs should be structured and include correlation identifiers where available:

- request ID;
- order ID;
- rider ID;
- offer ID;
- payment event ID;
- background job/event ID.

Do not log passwords, JWTs, webhook secrets, raw payment signatures, or unnecessary personal data.

### 16.2 Initial metrics

| Metric | Type | Purpose |
|---|---|---|
| `orders_created_total` | Counter | Order volume |
| `order_transition_total` | Counter | State transition activity and invalid-transition monitoring |
| `dispatch_jobs_processed_total` | Counter | Worker throughput |
| `dispatch_assignment_latency_seconds` | Histogram | Time from READY to assignment |
| `dispatch_offer_created_total` | Counter | Offer volume |
| `dispatch_offer_expired_total` | Counter | Rider response behaviour |
| `dispatch_no_candidate_total` | Counter | Supply/coverage gaps |
| `dispatch_assignment_conflict_total` | Counter | Concurrency conflicts |
| `rider_location_updates_total` | Counter | Location ingestion volume |
| `riders_stale_total` | Gauge or counter | Offline/stale rider count/events |
| `rider_active_orders` | Gauge | Capacity utilization |
| `sse_connections_active` | Gauge | Active tracking connections |
| `payment_webhook_invalid_total` | Counter | Invalid signature/timestamp events |
| `payment_webhook_duplicate_total` | Counter | Duplicate provider events |
| `outbox_pending_events` | Gauge | Publication backlog |
| `queue_wait_seconds` | Histogram | Background job delay |

Metrics should avoid unbounded labels such as raw order IDs, rider IDs, customer IDs, or email addresses.

## 17. Testing strategy at architecture level

### 17.1 Unit tests

Test pure business rules and transformations:

- order state transition matrix;
- cancellation policy;
- idempotency request fingerprint;
- payment signature construction and verification;
- rider freshness calculation;
- distance and candidate filtering;
- offer state transition rules;
- ETA calculation and bounds;
- delay reason classification.

### 17.2 Integration tests

Use real PostgreSQL and Redis test instances to verify:

- order creation and idempotency;
- payment webhook processing and duplicate event handling;
- outbox publication and worker consumption;
- Redis GEO insertion/search and stale rider removal;
- offer creation, acceptance, expiry, and reassignment;
- SSE snapshot and event streaming;
- AI tool authorization and grounded responses.

### 17.3 Concurrency tests

Concurrency tests must run against PostgreSQL because the design depends on PostgreSQL row locks, conditional updates, and partial unique indexes. SQLite is not an adequate substitute for these tests.

Required races include:

- two riders attempting to accept the same order;
- two dispatch workers processing the same order-ready event;
- multiple orders competing for a rider's final capacity slot;
- offer acceptance racing with expiry;
- order cancellation racing with acceptance;
- duplicate webhook deliveries;
- duplicate order requests using the same idempotency key.

Every race test must assert both the returned outcomes and the persisted database invariants.

### 17.4 Load and simulator tests

The simulator will create 200 orders and 100 moving riders, submit location updates, trigger ready events, process offers, and collect latency/error metrics.

A separate dispatch stress test should reproduce the evaluation target of 100 riders and 300 orders within two minutes. Success criteria include zero double assignments, zero rider capacity violations, no acceptance of expired offers, and no lost READY orders due to queue/outbox failures.

## 18. Initial technology choices

| Concern | Initial choice | Reason |
|---|---|---|
| Language | Python | Fast development and ecosystem support |
| HTTP framework | FastAPI | Validation, async support, generated OpenAPI docs |
| Relational database | PostgreSQL | Transactions, row-level locks, partial unique indexes, constraints |
| Fast location store | Redis GEO | Efficient nearby candidate lookup and high-frequency updates |
| Background processing | Celery | Established task execution and retry mechanisms |
| Queue broker | Redis | Keeps the initial deployment simple |
| Real-time delivery | SSE | Required direction is primarily server-to-customer |
| Containers | Docker Compose | Repeatable local/evaluation environment |
| AI integration | LLM tool/function calling | Natural-language responses grounded in backend tools |

These are initial choices, not claims that the system requires these exact products. Replacements should preserve the contracts and guarantees defined in this document.

## 19. Assumptions and explicit policy decisions

The following decisions fill gaps in the problem statement. They should be confirmed or adjusted in the detailed design before implementation.

| Topic | Initial decision | Rationale / note |
|---|---|---|
| Geography | One city, with city-scoped Redis location keys | Matches the brief and leaves room for future multi-city separation |
| Initial dispatch radius | Configurable, default 3 km | A starting configuration, not a fixed requirement |
| Offer order | Sequential nearest-first offers | Matches the stated 30-second offer-then-next behaviour |
| Pending offers and capacity | Unexpired pending offers count towards capacity when creating an offer; only assignments change the stored counter | Prevents one nearby rider being sent more offers than they can take |
| Order cancellation | Normal cancellation is allowed only before pickup, subject to actor policy | After pickup requires a separate incident/refund process |
| Customer cancellation | Initially allowed while PLACED; later states require restaurant/admin policy | Exact customer policy is not supplied by the brief |
| Payment ordering | Payment must succeed before restaurant moves order to ACCEPTED | Required by M6 |
| ETA | Approximate distance/speed calculation for v1 | Does not require an external mapping service |
| Location freshness | More than 60 seconds since last valid server-received ping means offline | Required by M3 |
| Queue semantics | At-least-once delivery with idempotent consumers | Realistic failure and retry model |
| Redis loss | Riders must send fresh pings before becoming dispatch candidates again | Prevents using stale locations after restart |
| Batch assignment | Two orders from one place, on one route | Added as a preference before the nearest-rider search (Document 04, Section 8.8) |
| Surge | Wider search and looser batching; no surge pricing | Document 04, Section 8.9 |
| Rate limiting | Included in v1 | The chosen bonus feature; Redis counters, limits set well above evaluator traffic |

## 20. Out of scope for the initial version

Unless required by later evaluation clarification, the following are not part of the initial mandatory implementation:

- multiple cities or cross-city dispatch;
- real payment processing or card-data handling;
- real push-notification provider integration;
- road-network routing or turn-by-turn navigation;
- route optimization beyond two orders;
- surge pricing or incentive calculation;
- advanced fraud detection;
- high-availability multi-region deployment.

The backend must still expose the APIs and operational hooks necessary for the assignment's automated tests.

## 21. Open design items to settle in detailed documents

These items are intentionally deferred to the next documents rather than guessed here:

1. Exact relational schema, enum definitions, foreign keys, partial indexes, check constraints, and data-retention policy.
2. Exact offer retry policy after all candidates are exhausted, including radius expansion and terminal/escalation behaviour.
3. Exact cancellation authority by order state and the assignment/capacity release rules.
4. Exact location freshness handling for candidate selection and concurrent offline transitions.
5. Exact offer notification mechanism beyond the required offers API.
6. Exact ETA formula, update throttling, and treatment of a rider who has not picked up the order yet.
7. Exact JWT claims, refresh approach, password policy, and admin permissions.
8. Exact webhook timestamp tolerance and handling of conflicting/reversed payment events.
9. Exact API status codes and every request/response schema.
10. Exact queue retry/backoff policy, dead-letter or failed-job handling, and worker concurrency settings.

## 22. Acceptance criteria for this architecture

The architecture is considered ready to guide implementation when:

- all required API routes and evaluation hooks are represented;
- API, worker, scheduler, database, and Redis responsibilities are separated;
- no dispatch or offer-timeout business logic is executed inside the HTTP request;
- PostgreSQL is clearly authoritative for orders, payment, assignments, offers, and rider capacity;
- Redis is used for fresh location indexing and transient messaging, not authoritative assignment state;
- transactional outbox and idempotent consumers cover critical asynchronous workflows;
- the double-assignment, over-capacity, late-acceptance, duplicate-payment, and duplicate-order protections are explicitly designed;
- SSE reconnection behaviour and the limitations of Pub/Sub are documented;
- AI support is restricted to authorized backend tools;
- test and deployment approaches cover the evaluator's scenarios.

---

## Appendix A — Required configuration variables

The following names are proposed for the initial configuration contract:

```env
APP_ENV=development

DATABASE_URL=postgresql://tomato:tomato@postgres:5432/tomato_live
REDIS_URL=redis://redis:6379/0

JWT_SECRET_KEY=replace-with-a-secure-secret
JWT_ALGORITHM=HS256
JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15

PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test
PAYMENT_WEBHOOK_TOLERANCE_SECONDS=300

ENABLE_EVAL_ENDPOINTS=true

DISPATCH_INITIAL_RADIUS_M=3000
DISPATCH_MAX_RADIUS_M=8000
DISPATCH_OFFER_TIMEOUT_SECONDS=30
RIDER_OFFLINE_SECONDS=60

ETA_DEFAULT_SPEED_KMPH=20
ETA_ROAD_DISTANCE_MULTIPLIER=1.3
```

These are example development/evaluation values. Real deployments must inject secrets securely and use environment-specific configuration. The webhook secret shown above is the exact test secret required by the assignment and must not be treated as a real production credential.

## Appendix B — Glossary

| Term | Meaning |
|---|---|
| Assignment | The authoritative relationship recording that a rider has accepted responsibility for an order |
| Candidate rider | A nearby rider returned by location search who may be considered for an offer |
| Dispatch offer | A time-limited request asking one rider to take an order |
| GEO index | Redis geospatial index used to find nearby rider coordinates |
| Idempotency key | Client-provided key used to make retries of a create operation safe |
| Outbox | Durable database record of an event that must be published asynchronously |
| Pub/Sub | Transient publish/subscribe event distribution; not a durable event log |
| Rider capacity | Maximum number of concurrent active assignments allowed for a rider |
| SSE | Server-Sent Events, a one-way server-to-client streaming mechanism over HTTP |
| Stale rider | Rider whose last valid location ping is older than the configured freshness threshold |
| State machine | Explicit set of valid states and permitted transitions |
