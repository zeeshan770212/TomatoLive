# Tomato Live — Rider Location & Live Tracking Design

| Field | Value |
|---|---|
| Document ID | TML-LOC-005 |
| Version | 1.2 |
| Status | Implemented; where they differ, the code decides |
| Date | 21 December 2026 |
| Scope | Rider GPS ingestion, Redis GEO indexing, location freshness, offline detection, SSE tracking, realtime event distribution, ETA calculation, privacy and scaling |
| Related documents | `01-system-architecture.md`, `02-database-design.md`, `03-order-and-payment-lifecycle.md`, `04-dispatch-engine-and-concurrency.md`, `06-api-contracts.md`, `07-deployment-testing-and-operations.md` |

---

## 1. Purpose

This document defines how Tomato Live receives rider location pings, keeps a current geospatial index, identifies stale/offline riders, and streams delivery progress to customers in real time.

The design must satisfy two related but different workloads:

1. **Location ingestion:** riders submit GPS coordinates approximately every five seconds. The write path must remain lightweight and avoid a permanent relational database write for every ping.
2. **Customer tracking:** an authorized customer opens a long-lived Server-Sent Events (SSE) connection and receives the order's current status, the assigned rider's location, and an ETA estimate as these values change.

The system must also support the dispatch engine's location needs. Dispatch uses Redis to discover nearby candidates, but PostgreSQL remains authoritative for durable rider eligibility, assignments, and capacity.

The central rules are:

- Redis GEO stores the latest searchable rider position; it is not a location-history database.
- Freshness is determined from server-received time, not an untrusted client clock.
- A rider whose last valid ping is more than 60 seconds old is excluded from new dispatch offers.
- Being online does not mean being available: dispatch must also check durable eligibility and remaining capacity in PostgreSQL.
- A stale rider may still have an active assignment. Offline detection prevents new offers; it does not silently cancel existing assignments.
- SSE is a read-only delivery channel. Order and assignment state continue to be owned by their domain modules and PostgreSQL.
- Redis Pub/Sub is transient. A reconnect always receives a fresh snapshot rather than relying on replay of every missed GPS ping.
- ETA is explicitly approximate in v1 and must not be represented as guaranteed navigation guidance.

## 2. Scope and requirement mapping

| Problem requirement | Design response |
|---|---|
| Rider location pings every 5 seconds | Authenticated `POST /api/riders/{id}/location`; Redis-only hot path for current position |
| Efficient location storage | Redis GEO index plus latest-location metadata and a last-seen sorted set |
| Redis GEO, PostGIS or similar | Redis GEO selected for v1 |
| Riders silent for 60 seconds go offline | Server-received timestamp, freshness filter, periodic cleanup |
| Nearest available rider | Dispatch queries GEO candidates, filters freshness, then checks eligibility/capacity in PostgreSQL |
| Customer sees rider move live | SSE endpoint at `GET /api/orders/{id}/track` |
| Status and ETA update in real time | Outbox-backed order events, rider location Pub/Sub events, ETA service |
| One deployable is acceptable | Location, ETA and tracking remain modules in the same codebase; API instances can scale horizontally |

This document defines the internal location and tracking behaviour. The final field-by-field public request/response schemas and OpenAPI examples will be consolidated in `06-api-contracts.md`.

## 3. Design principles

1. **Keep the GPS hot path short.** Authenticate, validate, atomically update Redis, publish an ephemeral event, and return.
2. **Do not persist every ping to PostgreSQL.** The mandatory scope requires current position and nearby search, not a durable five-second location history.
3. **Use server receipt time for freshness.** Client timestamps may be retained for diagnostics but cannot make an old location appear fresh.
4. **Update related Redis structures atomically.** GEO position, last-seen score, and location metadata must not contradict each other after a successful request.
5. **Treat location as a candidate signal.** A location result cannot authorize a rider assignment or override PostgreSQL capacity checks.
6. **Keep online, eligible, and available separate.** Fresh GPS means online; account state, rider preference, and capacity determine whether dispatch can offer work.
7. **Publish after updating state.** A location event describes a location already written to Redis.
8. **Use durable state for order changes.** Status and assignment events originate from committed PostgreSQL changes, normally through the transactional outbox.
9. **Authorize before streaming.** Every SSE connection is scoped to an order the authenticated actor may access.
10. **Recover from missed transient events.** Every new SSE connection starts with a fresh snapshot.
11. **Never throttle location writes to save work elsewhere.** ETA is sent with every ping by default; an optional interval can throttle ETA alone under load.
12. **Minimize location exposure and retention.** Only authorized order participants receive the rider's precise delivery location.

## 4. Location domain concepts

### 4.1 Location ping

A location ping is a rider-app report of the rider's current GPS coordinates. The server validates the payload and records the time it received the ping. A successful ping replaces the rider's latest indexed position.

The API does not treat a ping as proof that the rider is accepting work. It only establishes a recent location.

### 4.2 Online

A rider is **online for dispatch discovery** when the latest valid server-received location ping is no more than 60 seconds old.

```text
location_age_seconds = redis_now - last_received_at
online = location_age_seconds <= RIDER_OFFLINE_SECONDS
```

The configured v1 threshold is:

```env
RIDER_OFFLINE_SECONDS=60
```

The dispatch specification describes a rider as stale/offline when the age is greater than 60 seconds. The same strict comparison must be used by the candidate freshness filter and the offline sweeper.

### 4.3 Available for a new offer

Online is necessary but not sufficient. A rider is a dispatch candidate only when all of the following are true:

- the rider has a recent valid location;
- the rider profile exists and `is_enabled = TRUE`;
- the rider has `is_accepting_orders = TRUE`;
- `active_order_count` plus unexpired pending offers is below `capacity` in PostgreSQL;
- the rider has not already been offered the same order in the current search round;
- the rider is within the configured dispatch radius.

The location module supplies coordinates and freshness. The dispatch module applies the remaining conditions. The assignment transaction checks capacity again under a rider-row lock.

### 4.4 Stale location

A stale location is the last known coordinate whose server-received timestamp is older than the 60-second threshold. It may be retained briefly for an authorized tracking snapshot with an explicit `is_stale=true` indicator, but it must be removed from the searchable GEO index and must never be used for a new dispatch offer or a live ETA calculation.

### 4.5 Active tracking

A tracking session exists when an authorized client has an open SSE connection for an order. The session is a transport subscription, not a separate business entity. It does not change order state or rider assignment state.

## 5. Logical architecture

```mermaid
flowchart TB
    RiderApp[Rider App]
    CustomerApp[Customer App]

    subgraph API[FastAPI runtime]
        LocationAPI[Location endpoint]
        LocationService[Location service]
        TrackingAPI[SSE endpoint]
        TrackingService[Tracking service]
        ETA[ETA service]
    end

    subgraph Redis[Redis]
        GEO[(GEO index)]
        Freshness[(Last-seen sorted set)]
        Latest[(Latest location metadata)]
        PubSub[Pub/Sub channels]
    end

    subgraph Durable[Durable data and events]
        PG[(PostgreSQL)]
        Outbox[Outbox publisher]
    end

    RiderApp -->|GPS ping every ~5 sec| LocationAPI
    LocationAPI --> LocationService
    LocationService --> GEO
    LocationService --> Freshness
    LocationService --> Latest
    LocationService -->|Location event| PubSub

    PG --> Outbox
    Outbox -->|Committed status / assignment event| PubSub

    CustomerApp -->|GET /track| TrackingAPI
    TrackingAPI --> TrackingService
    TrackingService --> PG
    TrackingService --> Latest
    TrackingService --> ETA
    PubSub --> TrackingService
    TrackingService -->|SSE stream| CustomerApp
```

The diagram shows logical modules. Location ingestion, tracking, and ETA are modules within the same application codebase. API instances may be replicated; Redis distributes events between instances.

## 6. Redis data model

### 6.1 Canonical v1 keys

The initial deployment operates in one city. The following names align with the location and dispatch conventions established in the preceding design documents:

| Key / structure | Redis type | Member or fields | Purpose |
|---|---|---|---|
| `riders:geo:city` | GEO sorted set | Member = rider UUID; score/coordinate managed by Redis GEO | Current searchable rider positions |
| `riders:last_seen` | Sorted set | Member = rider UUID; score = server-received epoch milliseconds | Fast stale-rider discovery and freshness checks |
| `rider:location:{rider_id}` | Hash | `lat`, `lng`, `received_at_ms`, optional GPS metadata, optional sequence | Latest location snapshot for tracking and diagnostics |
| `auth:active:{user_id}` | String, 30-second TTL | The rider's profile ID, or `0` if the account or rider is disabled | Lets a ping check identity and eligibility without a PostgreSQL read on a cache hit |
| `tracking:rider:{rider_id}` | Pub/Sub channel | Location and stale-location events | Fan-out of one rider's location to authorized tracking connections |
| `tracking:order:{order_id}` | Pub/Sub channel | Status and assignment events | Fan-out of order lifecycle changes to order subscribers |

`riders:geo:city` is the concrete single-city GEO key. The `<city>` notation in the architecture and database documents describes the future city-scoping extension. `riders:last_seen` is the single-city last-seen index used by the dispatch design. When multi-city support is introduced, all location keys should be consistently city-scoped rather than adding a city suffix to only some structures.

The latest-location hash should have a short configurable retention window so an authorized tracking snapshot can distinguish a recently stale last-known location from a location that is no longer retained. The initial default is:

```env
RIDER_LOCATION_METADATA_TTL_SECONDS=300
```

This five-minute metadata retention does **not** extend the rider's online status. Online status remains controlled by the 60-second freshness threshold.

### 6.2 GEO coordinates

Redis GEO commands take longitude before latitude.

Illustrative write:

```text
GEOADD riders:geo:city 78.4867 17.3850 <rider-uuid>
```

The API accepts fields as `lat` and `lng`; the Redis adapter must deliberately map them to `(longitude, latitude)` in that order.

### 6.3 Last-seen sorted set

Every valid ping updates the rider member's score:

```text
ZADD riders:last_seen <received_at_epoch_ms> <rider-uuid>
```

Use one unit consistently. The design uses epoch milliseconds to make comparisons precise and to align with location metadata. Do not mix seconds and milliseconds in scores or environment settings.

A dispatch worker obtains GEO candidates and checks each candidate's last-seen score against the current Redis time. The periodic sweeper removes stale riders, but candidate filtering does not depend on the sweeper having run on time.

### 6.4 Latest-location hash

Example logical contents:

```text
rider:location:<rider_uuid>
  lat             = "17.3850"
  lng             = "78.4867"
  received_at_ms  = "1790000000000"
  accuracy_m      = "12.5"       # optional
  heading_deg     = "180.0"      # optional
  speed_mps       = "5.2"        # optional
  sequence        = "842"        # optional client sequence
```

The hash is a latest-value snapshot, not a history list. Each accepted ping overwrites its fields and refreshes its TTL.

### 6.5 Redis atomicity and clustering note

The GEO index, last-seen sorted set, and latest-location metadata should be changed atomically. A Lua script is the preferred v1 implementation because it can:

1. obtain the Redis server time;
2. reject a stale/out-of-order client sequence when sequence checking is enabled;
3. update GEO coordinates;
4. update the last-seen score;
5. update location metadata and TTL;
6. publish the location event after the data writes;
7. return the accepted server receipt timestamp.

For a future Redis Cluster deployment, every key touched by one Lua script must be placed in the same hash slot. This will require a shared hash tag in the key names (for example, `{city}`) or another partitioning strategy. The initial single-city deployment can use one Redis primary; the cluster key layout must be finalized before moving the script unchanged to Redis Cluster.

## 7. Location ingestion API

### 7.1 Required endpoint

```http
POST /api/riders/{id}/location
Authorization: Bearer <RIDER_JWT>
Content-Type: application/json
```

The route path is fixed by the problem statement and must remain exactly as specified. `{id}` is the rider identifier.

### 7.2 Request body

Minimum compatible request:

```json
{
  "lat": 17.3850,
  "lng": 78.4867
}
```

The implementation may support optional metadata:

```json
{
  "lat": 17.3850,
  "lng": 78.4867,
  "accuracy_m": 12.5,
  "heading_deg": 180.0,
  "speed_mps": 5.2,
  "sequence": 842,
  "client_recorded_at": "2026-12-21T14:48:00Z"
}
```

Optional properties must not be required by the evaluator. The backend must accept the minimum `{lat, lng}` payload.

| Field | Required | Validation | Use |
|---|---:|---|---|
| `lat` | Yes | Finite number in `[-90, 90]` | Latitude |
| `lng` | Yes | Finite number in `[-180, 180]` | Longitude |
| `accuracy_m` | No | Finite positive number within configured maximum | Diagnostic quality indicator |
| `heading_deg` | No | Finite number in `[0, 360)` | Direction metadata |
| `speed_mps` | No | Finite non-negative number within a generous physical sanity bound | Diagnostic/optional ETA input |
| `sequence` | No | Non-negative integer; monotonically increasing per rider when supplied | Reject delayed/out-of-order app reports |
| `client_recorded_at` | No | Valid timestamp | Diagnostics only; never used as online freshness time |

Reject `NaN`, positive/negative infinity, non-numeric values, missing coordinates, and out-of-range coordinates. Do not silently swap latitude and longitude.

The backend should avoid rejecting a rider solely because GPS accuracy is imperfect. When accuracy exceeds a configured quality threshold, the system may accept the ping for heartbeat purposes but mark it low quality and avoid using it for a precise ETA update. In v1 such a ping updates everything as usual, and its published event carries `low_accuracy: true`. The threshold is configuration, not a fixed business rule from the brief.

### 7.3 Authentication and authorization

- The caller must have the `RIDER` role.
- The authenticated rider identity must match the `{id}` path parameter.
- A rider cannot update another rider's position by changing the URL.
- Disabled/deactivated accounts must not continue to publish usable location updates.
- Admin impersonation, if ever implemented, must be an explicit audited operation; it is not part of the v1 rider endpoint.

A JWT is identity evidence, not a substitute for checking current account eligibility. The ping path reads the enabled flag from `auth:active:{user_id}` in Redis and falls back to PostgreSQL only on a cache miss, at most once per rider every 30 seconds. A disabled rider can therefore keep pinging for up to 30 seconds. Code that disables an account should delete the key to make it immediate; v1 has no such endpoint.

### 7.4 Location request processing

```mermaid
sequenceDiagram
    participant App as Rider App
    participant API as FastAPI Location API
    participant Auth as Auth / Rider authorization
    participant Redis as Redis Lua update
    participant PubSub as Redis Pub/Sub

    App->>API: POST /api/riders/{id}/location
    API->>Auth: Verify JWT, role and path rider ID
    Auth-->>API: Authorized rider
    API->>API: Validate coordinates and optional metadata
    API->>Redis: Atomic GEO + last-seen + metadata update
    Redis->>Redis: Use Redis server time
    Redis->>PubSub: Publish accepted location event
    Redis-->>API: Accepted + received_at_ms
    API-->>App: 200 location accepted
```

The request must not call the dispatch worker, perform a broad database query, calculate a route, or wait for customer SSE delivery. Its work should remain bounded and predictable.

### 7.5 Response

Illustrative success response (the final field-level contract is consolidated in Document 06):

```json
{
  "rider_id": "rider_101",
  "accepted": true,
  "received_at": "2026-12-21T14:48:00Z"
}
```

The response timestamp is assigned by the server/Redis operation. It must not echo the client's time as if it were the receipt time.

If Redis cannot accept the update, return a retryable service error (for example, HTTP 503) rather than acknowledging a location that was not stored. The rider app can retry the latest position on the next ping cycle.

## 8. Preventing stale and out-of-order location writes

### 8.1 Server time is authoritative

The server-received time determines freshness. `client_recorded_at` is diagnostic only because a rider device clock can be incorrect or manipulated.

Prefer obtaining the timestamp using Redis `TIME` inside the same Lua script that writes the GEO entry, ZSET score and metadata. This gives the location index one consistent time source even when several API instances receive pings.

### 8.2 Optional client sequence

When the rider app supplies a monotonically increasing `sequence`, store the last accepted sequence in the location metadata. Reject a ping whose sequence is less than or equal to the last accepted sequence, unless the rider has since gone offline: a restarted app may count from zero again. This prevents a delayed earlier request from overwriting a later location.

The sequence is a freshness aid, not a security credential. The server must still authenticate the rider and assign its own receipt time. Sequence checking must remain optional for compatibility with the minimum request contract; when no sequence is supplied, the most recently processed request wins.

### 8.3 Duplicate requests

A repeated request with the same sequence should not move the rider's location backward or make an old sample appear newer. Return `200` with `accepted: false` and the receipt time of the position that is stored.

### 8.4 Invalid GPS jumps

The v1 backend should validate coordinate ranges and metadata sanity. It may also apply a configurable implausible-jump check based on the previous point and elapsed time. Such a check must not blindly reject legitimate travel or GPS corrections. If implemented, a suspicious point can be stored as low confidence or rejected with a clear validation reason; it must not silently corrupt the dispatch GEO index.

The baseline implementation should begin with deterministic range validation and optional sequence handling. Advanced GPS map-matching is out of scope.

## 9. Rider online/offline lifecycle

### 9.1 Online detection

A valid location write updates:

- the GEO member;
- the `riders:last_seen` score;
- the latest-location hash and TTL.

The rider is online for dispatch when the age of their last-seen score is at most 60 seconds.

### 9.2 Offline sweeper

A periodic maintenance task finds riders whose last-seen score is older than the 60-second cutoff. A starting sweep interval can be five seconds; it is configurable and should be measured under load.

The sweeper must remove stale riders from the GEO index safely. The removal operation must re-check the last-seen score atomically before deleting the GEO member. Otherwise, a race is possible:

1. Sweeper reads an old score.
2. Rider sends a fresh ping, updating GEO and last-seen.
3. Sweeper deletes the GEO member using its earlier stale result.

Use a Lua script or equivalent atomic conditional operation: delete the GEO member and last-seen member only if the currently stored last-seen score is still at or before the cutoff. A fresh ping that wins first must remain searchable.

### 9.3 Candidate filter is the correctness guard

The sweeper is cleanup, not the only enforcement of the 60-second rule. Dispatch candidate selection must independently verify that each candidate has a last-seen score newer than the cutoff. Therefore, even if the sweeper is delayed, an offline rider cannot receive a new offer.

### 9.4 Offline tracking notification

When the sweeper transitions a rider from fresh to stale, it may publish one `location_stale` event on `tracking:rider:{rider_id}`. The event lets active customer tracking sessions stop presenting the marker as live.

Avoid publishing the same stale transition repeatedly. The sweeper should publish only when it successfully removes a currently stale member or otherwise records a one-time stale transition.

### 9.5 Returning online

A rider becomes searchable again only after a new valid location ping is accepted and the GEO and last-seen entries are restored. A previous location hash alone must not make the rider online.

### 9.6 Offline while carrying an order

Offline status only prevents new dispatch offers. It must not automatically:

- cancel an existing order;
- release an active assignment;
- decrement `active_order_count`;
- mark an order delivered;
- assume the rider abandoned the delivery.

The assigned order remains associated with the rider. Operations may use the stale-location signal for intervention. Any reassignment or incident workflow must be explicit and use the assignment state machine in Document 04.

## 10. Dispatch integration

### 10.1 Candidate lookup

The Dispatch module queries Redis GEO around the restaurant pickup coordinates using a configured search radius and nearest-first ordering.

Illustrative command:

```text
GEOSEARCH riders:geo:city
  FROMLONLAT <restaurant_lng> <restaurant_lat>
  BYRADIUS <radius_km> km
  ASC
  WITHDIST
```

The returned rider IDs and distances are candidate information only.

### 10.2 Freshness verification

For every candidate, verify that the `riders:last_seen` score exists and is no older than 60 seconds according to Redis time. A GEO member without a fresh last-seen record is excluded.

### 10.3 Durable eligibility and capacity

Dispatch batch-loads rider profiles from PostgreSQL and filters:

- disabled riders;
- riders with `is_accepting_orders = FALSE`;
- riders whose `active_order_count` plus unexpired pending offers is at or above `capacity`;
- riders already offered this order in the current search round;
- any other durable eligibility restriction defined by the Rider module.

The assignment transaction repeats the capacity check while holding the rider row lock. A successful Redis lookup never reserves capacity.

### 10.4 Location changes after offer creation

A rider may move after an offer is created. The distance snapshot in `dispatch_offers.distance_m` is audit data from offer creation; it is not a guarantee that the rider remains the nearest at acceptance time. The acceptance decision is based on offer validity, order state, rider identity, capacity and assignment invariants. The v1 policy does not continuously revoke an offer because the rider moved a few metres.

### 10.5 Location unavailable during dispatch

If Redis is unavailable or freshness cannot be checked, dispatch must fail closed: do not issue an offer based on unverified location. The queue job is retried with backoff, and the dispatch session remains recoverable. It must not infer a rider's position from an old PostgreSQL value.

## 11. Live tracking transport: SSE

### 11.1 Why SSE

SSE is selected because the customer-facing requirement is primarily server-to-client streaming:

- the rider sends GPS through an ordinary authenticated HTTP POST;
- the backend pushes location, status and ETA updates to the customer;
- the customer does not need bidirectional messaging over the same connection.

WebSockets could support future bidirectional features, but they add complexity that is unnecessary for the required tracking flow.

### 11.2 Required endpoint

```http
GET /api/orders/{id}/track
Authorization: Bearer <CUSTOMER_JWT>
Accept: text/event-stream
```

The path must remain exactly as specified in the problem statement.

### 11.3 Authorization

Before opening the stream:

1. Authenticate the caller.
2. Load the order and its current assignment.
3. Verify the caller is the customer who owns the order, or another explicitly permitted role under the API authorization policy.
4. Reject access to another customer's order.
5. Determine the current rider assignment, if one exists.
6. Subscribe only to the required order and rider event channels.

Do not authorize solely because the order ID is hard to guess. UUIDs are identifiers, not access controls.

### 11.4 Browser authentication consideration

The browser's native `EventSource` API does not generally allow an arbitrary `Authorization` header. Do not solve this by putting a long-lived JWT in the URL query string, where it may leak into logs, browser history, analytics, or proxy records.

Supported client choices are:

- use a secure, HttpOnly, same-site session cookie for browser SSE; or
- use `fetch()` with an Authorization header and parse the streaming response.

The endpoint's authentication contract remains consistent with the application's security design. The API implementation and README should document the selected client approach.

### 11.5 Response headers

The SSE response should include:

```http
Content-Type: text/event-stream
Cache-Control: no-cache, no-transform
Connection: keep-alive
X-Accel-Buffering: no
```

Reverse proxies must not buffer the stream. Compression should be configured so it does not delay small events. CORS must use an explicit trusted-origin policy when credentials are involved.

## 12. SSE event contract

Document 06 will define the formal API schema. The following event names and payload examples establish the v1 design.

### 12.1 `snapshot`

Sent immediately after a connection is authorized and subscribed. It contains the current order, assignment, latest rider location if available, and current ETA.

```text
event: snapshot
data: {
  "order_id": "order_101",
  "status": "PICKED_UP",
  "assignment": {
    "rider_id": "rider_101",
    "status": "PICKED_UP"
  },
  "rider_location": {
    "lat": 17.3850,
    "lng": 78.4867,
    "observed_at": "2026-12-21T14:48:00Z",
    "is_stale": false
  },
  "eta": {
    "seconds": 452,
    "minutes": 8,
    "target": "DELIVERY",
    "phase": "TO_CUSTOMER",
    "is_approximate": true,
    "calculated_at": "2026-12-21T14:48:00Z"
  },
  "tracking_state": "LIVE"
}
```

Possible `tracking_state` values include:

- `WAITING_FOR_RIDER`: no assignment exists yet;
- `LIVE`: an assignment exists and the latest rider location is fresh;
- `LOCATION_STALE`: assignment exists but the latest known location is stale;
- `LOCATION_UNAVAILABLE`: assignment exists but no retained location snapshot is available;
- `COMPLETED`: order is delivered;
- `CANCELLED`: order is cancelled.

### 12.2 `location`

Contains the latest accepted rider coordinate and server observation time. It does not imply a durable location-history entry.

```text
event: location
data: {
  "rider_id": "rider_101",
  "lat": 17.3860,
  "lng": 78.4872,
  "observed_at": "2026-12-21T14:48:05Z",
  "is_stale": false
}
```

### 12.3 `status`

Contains a committed order-status transition.

```text
event: status
data: {
  "order_id": "order_101",
  "status": "DELIVERED",
  "occurred_at": "2026-12-21T15:02:00Z"
}
```

Status events must be published only after the corresponding PostgreSQL transaction commits. The transactional outbox is the reliable source for these events.

### 12.4 `assignment`

Communicates that a rider was assigned or that the tracking assignment was released/replaced under an authorized workflow.

```text
event: assignment
data: {
  "order_id": "order_101",
  "rider_id": "rider_101",
  "status": "ASSIGNED",
  "assigned_at": "2026-12-21T14:40:00Z"
}
```

This event allows the tracking connection manager to subscribe to the newly assigned rider's location channel.

### 12.5 `eta`

Contains an updated estimate for order delivery.

```text
event: eta
data: {
  "order_id": "order_101",
  "seconds": 452,
  "minutes": 8,
  "target": "DELIVERY",
  "phase": "TO_CUSTOMER",
  "is_approximate": true,
  "calculated_at": "2026-12-21T14:48:10Z"
}
```

### 12.6 `location_stale`

Sent when the location freshness threshold is crossed.

```text
event: location_stale
data: {
  "rider_id": "rider_101",
  "last_observed_at": "2026-12-21T14:47:00Z",
  "tracking_state": "LOCATION_STALE",
  "eta": null
}
```

The client should stop animating the rider marker as if it were moving. It may display the last known point with a clear stale indicator, or hide the marker according to product UX.

### 12.7 `heartbeat`

A keep-alive event sent periodically even when no business event has occurred:

```text
event: heartbeat
data: {"at":"2026-12-21T14:48:15Z"}
```

A starting heartbeat interval is 15 seconds. It is a transport keep-alive, not a rider location update.

### 12.8 Event IDs and replay expectations

SSE may include an event `id` for diagnostics and client-side deduplication. However, Redis Pub/Sub does not provide a durable replay log. `Last-Event-ID` must not be represented as a guarantee that every missed location or status event can be replayed.

On any reconnect, the server sends a fresh authorized snapshot and then live events. The system guarantees recovery of the latest state, not delivery of every intermediate GPS ping.

## 13. SSE subscription and event-routing design

### 13.1 Redis channels

Use two channel families:

```text
tracking:order:{order_id}
tracking:rider:{rider_id}
```

- Order channels carry status, assignment and other order-specific events.
- Rider channels carry location and stale-location events for that rider.

This avoids publishing a separate copy of each five-second location update for every active order assigned to the rider.

### 13.2 Initial subscription

For an existing assignment, a tracking connection subscribes to:

1. `tracking:order:{order_id}`;
2. `tracking:rider:{rider_id}` for the currently assigned rider.

If no rider is assigned yet, subscribe only to the order channel. When an `assignment` event arrives, the gateway subscribes to the new rider channel. If an assignment is released, it removes the old rider-channel subscription.

### 13.3 Subscribe-before-snapshot ordering

Avoid a gap where an event occurs after the snapshot read but before the subscriber is active.

Recommended sequence:

1. Authenticate and authorize the order.
2. Load the current assignment to identify a rider channel if present.
3. Establish the order-channel subscription and current rider-channel subscription; wait for Redis subscription confirmation.
4. Read the current order/assignment snapshot and latest Redis location.
5. Emit `snapshot`.
6. Flush buffered live events received while the snapshot was being prepared, then continue streaming.

A duplicate event immediately after the snapshot is acceptable; missing a committed status or newer location because of an unprotected subscription gap is not.

When a new assignment appears during the stream, the order-channel assignment event triggers subscription to the rider channel. The connection manager should buffer/reconcile the most recent location around that subscription change so it does not wait indefinitely for the next GPS ping.

### 13.4 Multiplex subscriptions per API process

Do not open an independent Redis Pub/Sub TCP connection for every SSE client if the connection count becomes significant. Each API process should maintain a subscription manager that:

- keeps a bounded set of Redis channel subscriptions;
- multiplexes each channel to local SSE clients interested in it;
- removes local subscribers on disconnect;
- releases Redis channel subscriptions when no local client needs them;
- reconnects to Redis and re-establishes required subscriptions after a connection loss.

A simpler per-connection implementation may be acceptable for the first local prototype, but the interface should allow a shared manager so connection scaling does not require a redesign.

**v1 implementation:** the shared manager is `app/modules/tracking/hub.py`, with one Pub/Sub connection per API process. After that connection is lost, it resubscribes and tells every open stream to send a new `snapshot`.

### 13.5 Multi-instance behaviour

All API instances use the same Redis Pub/Sub infrastructure. A location event published by the instance receiving a rider ping can be received by the instance hosting the customer's SSE connection.

Each API process forwards an event only to its own locally connected authorized subscribers. It must not broadcast raw rider location to every connected customer.

### 13.6 Event filtering and isolation

A rider-channel subscription is established only after the server has verified that the order's current assignment points to that rider. Order-channel subscriptions are established only after order authorization. Do not allow clients to choose arbitrary Redis channel names or rider IDs.

## 14. Snapshot consistency and reconnection

### 14.1 Snapshot data sources

The snapshot combines:

| Field | Source of truth |
|---|---|
| Order status | PostgreSQL `orders` |
| Assignment and rider ID | PostgreSQL `rider_assignments` |
| Latest rider location | Redis `rider:location:{rider_id}` |
| Location freshness | Redis receipt timestamp compared with current time |
| Delivery coordinates | PostgreSQL order destination snapshot |
| ETA | ETA service, using current location and persisted order/restaurant coordinates |

Do not maintain a separate mutable order status in Redis.

### 14.2 Reconnection

On reconnect:

1. Authenticate the caller again.
2. Reauthorize access to the order.
3. Re-read the order and current assignment from PostgreSQL.
4. Read current location metadata from Redis, if available.
5. Recalculate ETA only if the location is fresh and the order is in a trackable state.
6. Subscribe to the relevant channels.
7. Send a new snapshot.

A disconnected customer does not cause rider location ingestion to stop. Location writes continue independently of the number of SSE subscribers.

### 14.3 Redis Pub/Sub interruption

If an API process loses its Redis Pub/Sub connection:

- the subscriber manager attempts bounded reconnects;
- it restores required subscriptions after reconnect;
- clients receive a fresh snapshot after recovery; and/or
- the server closes the stream so the client reconnects if it cannot safely restore the stream.

Do not pretend that Pub/Sub delivered messages while disconnected. The latest snapshot repairs the state gap.

Order events are delivered at least once and can arrive late, so a stream only forwards a status that moves the order forward from what it last sent.

### 14.4 Terminal order states

When the order reaches `DELIVERED` or `CANCELLED`, send the final status event and a final tracking snapshot if useful, then close the SSE stream after the terminal event has been flushed. This prevents completed orders from retaining unnecessary long-lived connections.

## 15. ETA design

### 15.1 Purpose and limitations

The ETA service provides a useful estimate based on the information available to the backend. The v1 implementation does not have road-network, traffic, turn, or route-closure information. It must therefore label its output as approximate.

A future routing provider can be hidden behind an `ETAProvider` or `RouteEstimator` interface without changing the SSE event structure.

### 15.2 Required coordinates

- Rider current coordinate: latest fresh Redis location.
- Restaurant pickup coordinate: `restaurants.latitude` and `restaurants.longitude`.
- Customer destination coordinate: `orders.delivery_latitude` and `orders.delivery_longitude`.

The order's delivery coordinates are snapshots and must not be replaced by a later customer profile/address change.

### 15.3 Haversine distance

Use Haversine distance to calculate great-circle distance between two coordinates.

For points `(lat1, lon1)` and `(lat2, lon2)`:

```text
R = 6371 km
phi1 = radians(lat1)
phi2 = radians(lat2)
delta_phi = radians(lat2 - lat1)
delta_lambda = radians(lon2 - lon1)
a = sin(delta_phi / 2)^2
    + cos(phi1) * cos(phi2) * sin(delta_lambda / 2)^2
c = 2 * atan2(sqrt(a), sqrt(1 - a))
distance_km = R * c
```

Validate and clamp floating-point intermediates where required to avoid numerical errors near the boundaries.

### 15.4 Road-distance approximation

Straight-line distance is shorter than typical road travel distance. Apply a configurable road-distance multiplier:

```env
ETA_ROAD_DISTANCE_MULTIPLIER=1.3
```

Then:

```text
estimated_road_distance_km = haversine_distance_km * ETA_ROAD_DISTANCE_MULTIPLIER
```

The multiplier is a coarse assumption, not a measured road route.

### 15.5 Average speed

Use a configurable initial average speed:

```env
ETA_DEFAULT_SPEED_KMPH=20
```

A later version may estimate rider speed from a short window of valid GPS observations, but it must smooth noise and reject implausible spikes. The v1 baseline should remain deterministic and should not depend on one noisy reported speed value.

### 15.6 Delivery ETA before pickup

Before the order reaches `PICKED_UP`, the rider is travelling toward the restaurant. The customer still needs an estimate for delivery, not just the rider's arrival at the restaurant.

For v1, calculate:

```text
rider_to_restaurant_minutes = road_distance(rider, restaurant) / avg_speed * 60
restaurant_to_customer_minutes = road_distance(restaurant, customer) / avg_speed * 60
estimated_delivery_eta = rider_to_restaurant_minutes
                        + pickup_handling_buffer_minutes
                        + restaurant_to_customer_minutes
```

Use a configurable initial handling buffer:

```env
ETA_PICKUP_HANDLING_MINUTES=3
```

Expose `phase = TO_PICKUP` so the customer understands that the rider is still travelling to the restaurant. The ETA target remains `DELIVERY`.

### 15.7 Delivery ETA after pickup

Once the order is `PICKED_UP`:

```text
estimated_delivery_eta_minutes =
    road_distance(rider, customer) / avg_speed_kmph * 60
```

The restaurant leg and pickup handling buffer are no longer included.

### 15.8 Rounding and bounds

- Round `minutes` upward so the API does not imply more precision than the estimate supports.
- Apply configurable minimum and maximum bounds to avoid nonsensical output.
- Return `null` rather than a fabricated number when the rider location is missing, stale, or low accuracy, or a required coordinate is unavailable.
- Do not return negative ETA values.
- Include `calculated_at`, `phase`, `target`, and `is_approximate=true` in the event.

Initial configuration can include:

```env
ETA_MIN_MINUTES=1
ETA_MAX_MINUTES=180
```

These are guardrails for the estimate, not service-level guarantees.

### 15.9 Recalculation and emission throttling

The calculation is a few arithmetic operations, so ETA is recalculated and sent with every accepted ping. Customers see it move, and a short test observes it change.

Recommended v1 policy:

- process the latest location event;
- recalculate ETA on every accepted ping; `ETA_MIN_RECALC_INTERVAL_SECONDS` (default `0`) can throttle this under load;
- recalculate immediately on assignment, pickup, or other relevant order-state changes;
- emit an `eta` event after each recalculation, carrying both `seconds` (unrounded estimate) and `minutes` (rounded up for display);
- always send the current ETA in a new snapshot.

Location events can still be sent for every accepted ping. ETA event throttling must not throttle the underlying location write.

### 15.10 Sensible ETA tests

Test known points with known approximate great-circle distances, zero/very short distance, missing coordinates, stale locations, a rider en route to pickup, and a rider after pickup. Assert that results are positive/bounded and that ETA target/phase change correctly at pickup.

## 16. Location write volume and scaling

### 16.1 Expected ping rate

With one ping every five seconds:

```text
location_updates_per_second = active_riders / 5
```

| Active riders | Approximate location requests/sec |
|---:|---:|
| 100 | 20 |
| 1,000 | 200 |
| 10,000 | 2,000 |
| 50,000 | 10,000 |

These figures are request-rate calculations, not measured capacity claims. Actual throughput must be benchmarked with the selected Redis instance, API worker count, network, payload and event fan-out.

### 16.2 Keep PostgreSQL out of the ping hot path

A normal location ping should not insert a row in PostgreSQL. It should not create a Celery job per ping. Redis receives the latest location, last-seen time and optional transient event.

PostgreSQL is still used when dispatch checks rider profile/capacity and when the tracking snapshot reads order/assignment state. Those operations occur at dispatch or connection lifecycle boundaries, not as a permanent write for every GPS sample.

### 16.3 API horizontal scaling

The FastAPI API can run multiple processes/containers behind a load balancer. Any instance can receive a rider ping because location state is shared in Redis. Any instance can host an SSE connection because event distribution is shared through Redis Pub/Sub.

Do not keep authoritative rider coordinates only in an API process's memory.

### 16.4 Redis capacity and bottlenecks

The location path makes several Redis operations per ping. Prefer one Lua script or one atomic operation to reduce round trips and avoid partial updates. Monitor command latency, CPU, network throughput, memory, Pub/Sub fan-out and blocked clients.

At sustained high rates, test Redis CPU and network capacity before increasing API replicas. More API instances do not solve a saturated Redis primary. If required, shard by city or geographic partition and ensure each rider's related location keys remain in a compatible partition.

### 16.5 Backpressure and failure behaviour

- Set bounded request body sizes and connection limits.
- Use connection and command timeouts for Redis.
- Return a retryable error if a location write cannot be committed to Redis.
- Do not queue an unbounded backlog of old GPS pings; old locations lose value quickly.
- When under pressure, prefer processing the newest location for a rider over replaying a long backlog of stale positions.
- Keep event payloads small; do not publish addresses, JWTs, or unnecessary customer data with a location event.

### 16.6 Location rate limiting

The normal rider rate is one ping every five seconds. Rate limits must tolerate normal jitter and retries. A very restrictive generic API limit could incorrectly reject legitimate GPS reports.

Use rider-scoped protection against abusive bursts, with a configurable short-window threshold materially above the normal five-second rate. Record dropped/throttled pings and ensure a throttled ping does not refresh last-seen. Exact thresholds should be set from simulator tests.

## 17. Failure handling

| Failure | Required behaviour |
|---|---|
| Redis unavailable during location write | Return retryable error; do not claim the ping was stored |
| Duplicate or older sequence | Do not overwrite a newer accepted coordinate or refresh freshness from an old sample |
| Invalid coordinates | Reject with validation error; do not modify GEO or last-seen |
| Offline sweeper delayed | Dispatch freshness filter still excludes riders older than 60 seconds |
| Fresh ping races with offline cleanup | Atomic conditional cleanup must not remove the fresh GEO update |
| Redis restarts and loses location index | Riders become unavailable until they send fresh pings and are re-indexed |
| Rider goes offline while assigned | Keep assignment; mark location stale; do not decrement capacity automatically |
| Customer disconnects | Release local SSE resources; reconnect obtains fresh snapshot |
| API instance loses Pub/Sub connection | Reconnect and resubscribe, or close stream so client reconnects; do not claim missed events were replayed |
| Outbox publisher is delayed | Current order state remains correct; status event is eventually published after publisher recovery |
| ETA input is missing or stale | Return null/unavailable ETA rather than using old coordinates as current |
| Customer requests another customer's order | Reject before opening the stream |
| SSE client reads slowly | Bound per-client buffers; coalesce superseded location/ETA events or terminate slow connection |

## 18. Security and privacy

### 18.1 Authentication and access

- Rider location writes require a valid rider JWT and matching rider path ID.
- SSE requires an authenticated caller and order-level authorization.
- A customer receives location only for an order they are authorized to view.
- A rider receives no access to another rider's location history through the location endpoint.
- The evaluation endpoint and admin tools remain separately protected.

### 18.2 Location privacy

Precise rider coordinates are sensitive operational data. Expose them only to authorized participants of an active/trackable order. Do not provide a general endpoint that returns all riders or arbitrary rider coordinates.

Do not log raw coordinates by default. Structured logs should use rider/order IDs, event outcome, freshness age and processing latency. If coordinates are needed during a limited debugging session, use explicit access controls and short retention.

### 18.3 Transport and infrastructure

- Use HTTPS/TLS outside local development.
- Keep Redis private and authenticated; do not expose its port publicly.
- Restrict database and Redis network access to application containers.
- Apply explicit CORS origins.
- Avoid JWTs in query strings.
- Encode SSE data as JSON; never concatenate untrusted text directly into SSE control fields.
- Close or reauthorize long-lived SSE streams when the access token expires or the user's authorization is revoked, according to the session policy.

### 18.4 Retention

The required design stores latest coordinates in Redis and does not create a permanent location history. The metadata TTL is configurable and initially five minutes. GEO membership is removed on offline detection after more than 60 seconds without a valid ping.

If future product requirements need historical routes, define a separate consent, access, retention and deletion policy before recording a GPS trail.

## 19. Observability

### 19.1 Structured logs

Recommended event names:

- `rider.location.accepted`
- `rider.location.rejected`
- `rider.location.stale_sequence`
- `rider.offline.detected`
- `rider.online.restored`
- `tracking.sse.connected`
- `tracking.sse.disconnected`
- `tracking.sse.reconnected`
- `tracking.pubsub.reconnected`
- `tracking.snapshot.sent`
- `tracking.eta.calculated`
- `tracking.eta.skipped_stale_location`

Useful fields include `rider_id`, `order_id` when applicable, `received_at_ms`, `location_age_seconds`, `processing_ms`, `reason_code`, `connection_id` (non-secret), and API instance ID. Do not include JWTs or raw secrets.

### 19.2 Metrics

| Metric | Type | Purpose |
|---|---|---|
| `rider_location_updates_total` | Counter | Accepted location pings |
| `rider_location_rejections_total` | Counter | Invalid, unauthorized, stale-sequence or throttled pings by reason |
| `rider_location_write_duration_seconds` | Histogram | Location endpoint/Redis write latency |
| `rider_location_active_index_size` | Gauge | Riders currently indexed in GEO |
| `riders_offline_total` | Counter | Offline transitions detected |
| `riders_online_current` | Gauge | Freshly indexed riders |
| `rider_location_stale_age_seconds` | Histogram/Gauge | Age of location data observed by consumers |
| `tracking_sse_connections_active` | Gauge | Current SSE connections |
| `tracking_sse_connections_total` | Counter | Total SSE connection attempts |
| `tracking_sse_disconnects_total` | Counter | Disconnects by reason |
| `tracking_pubsub_reconnects_total` | Counter | Pub/Sub recovery events |
| `tracking_events_published_total` | Counter | Location/status/ETA event publication |
| `tracking_events_dropped_total` | Counter | Events dropped due to bounded backpressure |
| `tracking_snapshot_duration_seconds` | Histogram | Snapshot construction time |
| `tracking_eta_calculations_total` | Counter | ETA calculations and outcome |
| `tracking_eta_calculation_duration_seconds` | Histogram | ETA computation duration |

Avoid high-cardinality metric labels such as rider ID, order ID, connection ID, or raw error message. Those belong in structured logs/traces.

### 19.3 Alerts and operational thresholds

Alert thresholds should be tuned after baseline load tests. Important conditions include:

- Redis location-write latency or error rate exceeds an agreed threshold;
- location index size unexpectedly collapses;
- offline rider count rises sharply;
- active SSE connections approach configured process limits;
- Pub/Sub reconnects or event drops increase;
- snapshot latency becomes excessive;
- the outbox backlog delays order-status events.

## 20. Testing strategy

### 20.1 Unit tests

- latitude and longitude boundaries;
- `NaN`, infinity and invalid types;
- longitude/latitude mapping into Redis GEO;
- optional metadata validation;
- server receipt timestamp handling;
- optional monotonic sequence comparison;
- Haversine distance for known coordinate pairs;
- road multiplier and speed conversion;
- pre-pickup versus post-pickup ETA phase;
- ETA bounds and stale-location behaviour;
- SSE serialization and event names.

### 20.2 Redis integration tests

Run against a real Redis instance. Verify:

1. A location ping creates/updates one GEO member.
2. A location ping updates the last-seen score and latest metadata consistently.
3. Redis GEO returns nearby riders in distance order.
4. A rider becomes ineligible for dispatch after the 60-second threshold.
5. Offline cleanup removes stale GEO membership.
6. A fresh ping racing with cleanup remains indexed.
7. An older sequence cannot overwrite a newer location.
8. Location metadata TTL behaves as configured.
9. Redis loss causes a safe error rather than a false success.
10. Location Pub/Sub events contain the accepted server timestamp and expected rider identifier.

Use a controllable clock or Redis test setup for threshold tests. Avoid tests that depend on sleeping for a full minute.

### 20.3 SSE integration tests

Run the FastAPI application with real PostgreSQL and Redis test instances. Verify:

- the customer can subscribe to their own order;
- an unrelated customer receives 403/404 according to the API policy;
- the initial snapshot contains current order and assignment state;
- a location event reaches the correct subscriber;
- another rider's location is not leaked;
- status changes from the outbox reach the subscriber after commit;
- an assignment event causes the gateway to subscribe to the rider channel;
- `location_stale` stops the client from treating the last point as live;
- heartbeat events are emitted;
- reconnect receives a fresh snapshot;
- no missed-event replay is incorrectly promised;
- delivered/cancelled terminal state closes the stream cleanly;
- a slow client cannot create an unbounded in-memory event queue.

### 20.4 Concurrency tests

- multiple pings for one rider arrive concurrently;
- an old sequence arrives after a newer sequence;
- offline cleanup runs concurrently with a fresh ping;
- multiple API instances publish and receive rider events;
- a customer reconnects during an assignment change;
- rider location becomes stale while an order is active;
- multiple customers tracking different orders assigned to the same rider receive only the permitted rider-location events.

### 20.5 Load tests

Use the simulator and a dedicated location load test. Test at least:

| Scenario | Target |
|---|---|
| 100 riders, 5-second pings | Approximately 20 location writes/sec |
| 1,000 riders, 5-second pings | Approximately 200 location writes/sec |
| 10,000 simulated riders, 5-second pings | Approximately 2,000 location writes/sec, subject to available test infrastructure |
| 100 simultaneous SSE clients | Verify fan-out and connection cleanup |
| Reconnect burst | Many clients reconnect and receive snapshots without unbounded queueing |
| Redis restart | Fresh pings restore online index; stale pre-restart locations are not trusted |

Record p50/p95/p99 write latency, Redis CPU/network, API CPU/memory, event fan-out latency, active SSE connections, dropped events and recovery time. Do not claim a throughput target as achieved until the benchmark is run and reported.

## 20a. Maps and arrival times

- **Routes:** routes follow roads, unless `ROUTING_URL` is `off`. Answers are kept in Redis for a day, and positions are rounded to 11 metres so that nearby requests share one. If the server fails it is left alone for 30 seconds, and routes are straight lines meanwhile.
- **Asking rarely:** the page shortens the route itself as the rider moves. It asks for a new one only when the order's status changes or the rider is more than 80 metres off the route.
- **Privacy:** the routing server receives positions, never names or order IDs. Restaurants cannot request a route, because it ends at the customer's door.
- **Restaurants get a timer, not a map:** `/api/restaurants/{id}/arrivals` estimates each rider's arrival. If the rider has a nearer pickup first, that detour and its handling time are included.
- **Turns:** the route lists each place where the rider has something to do, as an index into its points. Going straight on and changes of road name are left out. The rider's page measures the distance to each turn itself, with every GPS fix, and never waits for the server.
- **Doubling back:** a route may use the same street twice. The page remembers how far the rider has come, so that it does not jump to the later part.
- **Address search:** `/api/places` and `/api/places/at` ask a Photon server (`GEOCODING_URL`). A search is sent with the person's position rounded to 11 km. Answers are kept for a day under a hash, so neither the words nor the place can be read from Redis. If the server fails it is left alone for 15 seconds, and people choose an area or move the map.
- **The pin decides:** the address text is for people to read. Distance, fees, and routes use the pin.
- The ETA still uses straight-line distance (Section 15), so that it never depends on another service.

## 21. Configuration

Initial configuration set:

```env
# Rider location
RIDER_LOCATION_PING_INTERVAL_SECONDS=5
RIDER_OFFLINE_SECONDS=60
RIDER_LOCATION_METADATA_TTL_SECONDS=300
RIDER_LOCATION_SWEEP_INTERVAL_SECONDS=5
RIDER_LOCATION_MAX_ACCURACY_METERS=250

# ETA approximation
ETA_DEFAULT_SPEED_KMPH=20
ETA_ROAD_DISTANCE_MULTIPLIER=1.3
ETA_PICKUP_HANDLING_MINUTES=3
ETA_MIN_MINUTES=1
ETA_MAX_MINUTES=180
ETA_MIN_RECALC_INTERVAL_SECONDS=0

# SSE
SSE_HEARTBEAT_INTERVAL_SECONDS=15
SSE_CLIENT_BUFFER_MAX_EVENTS=100
```

The five-second ping interval describes expected rider-app behaviour; the backend must tolerate jitter. `RIDER_OFFLINE_SECONDS=60` is the business freshness threshold from the brief. Other values are v1 defaults and should be tuned by tests.

## 22. Implementation boundaries

Suggested module layout:

```text
app/
  modules/
    locations/
      router.py
      schemas.py
      service.py
      redis_repository.py
      geo_index.py
      freshness.py
      offline_sweeper.py

    tracking/
      router.py
      service.py
      authorization.py
      snapshot.py
      sse.py
      subscription_manager.py
      event_router.py

    eta/
      service.py
      haversine.py
      models.py
      config.py

  infrastructure/
    redis.py
    pubsub.py
```

Responsibilities:

- `locations.router`: HTTP parsing and rider authentication dependency.
- `locations.service`: validate the authenticated rider's request and orchestrate the Redis write.
- `locations.redis_repository`: Redis hash/GEO/ZSET access and Lua script invocation.
- `locations.freshness`: shared freshness evaluation helpers used by dispatch and tracking.
- `locations.offline_sweeper`: periodic stale-member cleanup and one-time stale event publication.
- `tracking.authorization`: resource-level access checks for an order.
- `tracking.snapshot`: combine PostgreSQL order/assignment state with Redis latest location.
- `tracking.subscription_manager`: multiplex Redis subscriptions to local SSE clients.
- `tracking.sse`: encode events and manage stream lifecycle/heartbeats.
- `eta.service`: calculate and throttle approximate delivery estimates.

Dispatch may call the Location module's candidate/freshness interface, but it must still perform durable eligibility and capacity checks through its own repository/transaction logic. The Location module must not assign riders.

## 23. Out of scope for v1

The initial implementation does not require:

- permanent storage of every five-second GPS ping;
- historical route playback;
- real road-network routing or live traffic integration;
- map matching or geofencing;
- WebSocket bidirectional messaging;
- multi-city or global geospatial partitioning;
- rider-to-customer chat or voice calls;
- customer-controlled location sharing beyond the active order's tracking authorization;
- machine-learning ETA prediction.

These features can be considered after the required location, dispatch and SSE behaviours are correct and measured.

## 24. Open decisions to confirm before implementation

| Decision | Proposed v1 choice | Why it needs confirmation |
|---|---|---|
| Optional ping sequence | Accept optional `sequence`; use it when supplied | The brief only requires coordinates, so evaluation compatibility must be preserved |
| Low-accuracy GPS | Accept for heartbeat but mark low confidence; exclude from precise ETA if above threshold | Avoid falsely taking riders offline due to poor GPS while avoiding misleading tracking |
| Stale location retention | Keep latest metadata for up to five minutes with explicit stale marker; remove GEO membership after 60 seconds | Lets the customer see when the last location was observed without making it dispatch-eligible |
| Browser SSE authentication | Secure cookie or `fetch()` streaming with Authorization header | Native `EventSource` cannot set arbitrary Authorization headers |
| ETA before pickup | Estimate delivery time as rider-to-restaurant + pickup buffer + restaurant-to-customer | Customer needs delivery ETA, while the rider is still approaching pickup |
| ETA tuning | 20 km/h average, 1.3 road multiplier, 3-minute pickup buffer as configurable defaults | These are approximations and must be validated against simulator expectations |
| Redis Pub/Sub scaling | Shared subscription manager per API process | Avoid one Redis connection per SSE client as connection count grows |

If an evaluation requirement specifies a different location payload, SSE authentication mode, or ETA convention, update the API contract and implementation while preserving the core guarantees: server-side freshness, authorized tracking, and no stale locations used for dispatch.

## 25. Acceptance criteria

This design is ready to implement when the following can be demonstrated:

- [ ] `POST /api/riders/{id}/location` accepts the required `{lat, lng}` body and checks rider identity.
- [ ] Coordinates are validated and stored in Redis GEO with longitude/latitude in the correct order.
- [ ] Last-seen time is assigned by the server/Redis, not trusted from the rider device.
- [ ] GEO, last-seen, and latest-location metadata are updated atomically.
- [ ] A rider older than 60 seconds is excluded from dispatch even if the cleanup task has not run.
- [ ] The offline sweeper cannot delete a concurrently refreshed rider location.
- [ ] Offline status does not silently release active assignments or rider capacity.
- [ ] `GET /api/orders/{id}/track` authenticates and authorizes the caller before streaming.
- [ ] SSE sends an initial snapshot and streams location, status, assignment, ETA, stale-location and heartbeat events as applicable.
- [ ] Reconnection returns a fresh snapshot; no durable replay guarantee is claimed for Redis Pub/Sub.
- [ ] Only the authorized order's customer/participants receive its rider tracking information.
- [ ] ETA is bounded, labelled approximate, and unavailable when location is stale or missing.
- [ ] The location path does not perform a PostgreSQL write for every GPS ping.
- [ ] Redis/API/SSE metrics and structured logs are available without exposing raw secrets or unnecessary precise location data.
- [ ] Integration and load tests exercise location freshness, SSE fan-out, reconnects and Redis failure recovery.

---

## Appendix A. Key terminology

| Term | Meaning |
|---|---|
| GPS ping | One rider-app report of current coordinates |
| GEO index | Redis geospatial structure used to search nearby rider positions |
| Last-seen score | Server-received timestamp used to determine location freshness |
| Online rider | Rider with a valid location ping no older than the configured 60-second threshold |
| Available rider | Online rider who is enabled, accepting work and below capacity |
| Stale location | Last known coordinate older than the freshness threshold |
| SSE | Server-Sent Events, a one-way server-to-client stream over HTTP |
| Pub/Sub | Transient message distribution; not a durable event log |
| Snapshot | Current authorized order, assignment, location and ETA state sent when a tracking connection starts or reconnects |
| ETA | Approximate estimated time until delivery, based on configured speed and distance assumptions |

## Appendix B. Related implementation commands

Illustrative local Redis checks:

```text
# Add a rider coordinate
GEOADD riders:geo:city 78.4867 17.3850 rider-101

# Find candidates within a radius, nearest first
GEOSEARCH riders:geo:city FROMLONLAT 78.4867 17.3850 BYRADIUS 3 km ASC WITHDIST

# Update/inspect last-seen timestamp (milliseconds)
ZADD riders:last_seen 1790000000000 rider-101
ZSCORE riders:last_seen rider-101

# Inspect latest location metadata
HGETALL rider:location:rider-101

# Remove an offline rider from the GEO index after an atomic freshness recheck
ZREM riders:last_seen rider-101
ZREM riders:geo:city rider-101
```

The final two commands are illustrative only. Production cleanup must use an atomic conditional operation so it cannot delete a rider whose location was refreshed after the sweeper read the old score.
