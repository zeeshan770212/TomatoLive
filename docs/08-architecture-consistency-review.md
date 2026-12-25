# Tomato Live — Architecture Consistency Review

| Field | Value |
|---|---|
| Document ID | TML-REVIEW-008 |
| Version | 1.2 |
| Status | Completed — design baseline reconciled |
| Date | 21 December 2026 |
| Scope | Cross-document consistency review of Documents 01–07 |
| Inputs | The Tomato Live problem statement and the seven design documents |
| Output | Canonical decisions, amendments, residual assumptions, and design-freeze criteria |

---

## 1. Purpose

This document records the cross-document consistency review of the seven primary Tomato Live design documents. The review checks that architecture, schema, lifecycle rules, dispatch concurrency, location/tracking, API contracts, and deployment/test plans describe the same system.

The review also establishes a decision register for details that were previously represented differently in more than one document.

This is a **design review**, not an implementation audit. No running application, database migration, automated test suite, or deployment has yet been verified by this document. The statements below describe the reconciled design baseline that implementation should follow.

## 2. Review outcome

**Outcome: the seven-document design set is coherent enough to proceed to implementation after the remaining external/business assumptions in Section 8 are acknowledged.**

The review found and reconciled mismatches in:

1. Redis key and Pub/Sub channel names, including the database-design key table.
2. Configuration-variable names and default values.
3. PostgreSQL row-lock ordering and rider-acceptance transaction sequencing.
4. Redis/network reads occurring near transaction descriptions without an explicit outside-lock boundary.
5. Candidate capacity screening during offer creation without an explicit rider-row lock.
6. Rider online/freshness behaviour at offer acceptance.
7. Migration filenames and ordering.
8. Document filenames, cross-references, and the repository documentation layout.

The review also verified that the fixed evaluation contracts are consistently represented in the API and deployment documents. A few problem-statement details remain intentionally labelled as assumptions rather than presented as confirmed facts.

## 3. Document ownership and precedence

Each detailed document owns a specific part of the design. If two documents appear to disagree in the future, use this ownership model and update the affected documents together.

| Document | Owns | Does not redefine |
|---|---|---|
| `01-system-architecture.md` | Overall architecture, module boundaries, runtime processes, data ownership, system-level invariants | Column-level schema, endpoint schemas, detailed algorithms |
| `02-database-design.md` | PostgreSQL tables, columns, relationships, constraints, indexes, migration sequence, transaction/lock rules | Public HTTP schemas and product policy wording |
| `03-order-and-payment-lifecycle.md` | Order/payment states, actors, transitions, cancellations, webhook semantics | Dispatch candidate algorithm and physical database schema |
| `04-dispatch-engine-and-concurrency.md` | Candidate selection, dispatch sessions, offer lifecycle, assignment, expiry, retries, concurrency | Public order lifecycle and location storage implementation |
| `05-location-and-tracking.md` | GPS ingestion, Redis location structures, offline detection, SSE, event fan-out, ETA | Durable order/assignment authority |
| `06-api-contracts.md` | Exact HTTP/SSE paths, headers, request/response schemas, authorization, errors, OpenAPI | Internal transaction implementation |
| `07-deployment-testing-and-operations.md` | Runtime topology, configuration, migrations as executed, CI, simulator, load tests, runbooks | Business state-machine definitions |
| `08-architecture-consistency-review.md` | Cross-document decision register and resolved discrepancies | Detailed domain contracts owned by Documents 01–07 |

The problem statement's exact test-hook paths and field names take precedence over internal naming preferences. Internal implementation may add fields to non-fixed endpoints, but fixed evaluation responses must preserve the required shapes.

## 4. Reconciled findings

| ID | Severity | Finding | Documents affected | Resolution | Status |
|---|---|---|---|---|---|
| CR-01 | High | Architecture used namespaced city keys while dispatch/location used unprefixed single-city Redis keys | 01, 04, 05 | Adopt the concrete v1 Redis key names listed in Section 5.1; architecture now matches the detailed location/dispatch documents | Resolved |
| CR-02 | High | Architecture described generic Pub/Sub channels while location/tracking defined order- and rider-scoped channels | 01, 05 | Use `tracking:rider:{rider_id}` and `tracking:order:{order_id}` | Resolved |
| CR-03 | High | Row-lock order differed: one flow omitted `dispatch_sessions`, while another included it | 01, 02, 03, 04 | Define one canonical existing-row lock order in Section 5.2 and update the transaction descriptions | Resolved |
| CR-04 | High | Acceptance-time rider freshness was implied but not defined consistently | 02, 04, 05, 06 | Superseded by CR-18: location age is checked when offering, not when accepting | Resolved |
| CR-05 | Medium | Dispatch radius and offer timeout had multiple environment-variable names/units | 01, 04, 07 | Use metre-based `DISPATCH_INITIAL_RADIUS_M` and `DISPATCH_OFFER_TIMEOUT_SECONDS` | Resolved |
| CR-06 | Medium | GPS accuracy threshold differed between location and deployment docs | 05, 07 | Canonical default is `RIDER_LOCATION_MAX_ACCURACY_METERS=250` | Resolved |
| CR-07 | Medium | SSE heartbeat had different variable names and intervals | 05, 07 | Canonical default is `SSE_HEARTBEAT_INTERVAL_SECONDS=15` | Resolved |
| CR-08 | Medium | Migration example filenames/order differed between database and operations docs | 02, 07 | Use the nine-revision sequence in Section 5.5 and Document 02 | Resolved |
| CR-09 | Medium | Several documents referenced filenames marked as planned that did not match the files actually created | 01–06 | Cross-references now use the actual filenames and completed-document status | Resolved |
| CR-10 | Medium | Repository tree placed design docs in subdirectories while README instructions linked to flat `docs/` paths | 07 | Use a flat `docs/` directory containing the numbered Markdown files | Resolved |
| CR-11 | Medium | A rider could be considered online during candidate search but become stale before accepting | 02, 04–06 | Superseded by CR-18: an authenticated accept proves the rider is online | Resolved |
| CR-12 | Low | Architecture event list omitted tracking event types present in the detailed SSE contract | 01, 05, 06 | Include `assignment` and `location_stale` in the system-level event vocabulary | Resolved |
| CR-13 | High | Dispatch flow could be read as performing Redis candidate discovery while PostgreSQL business-row locks were held | 01, 02, 04 | Perform GEO/freshness reads before the short PostgreSQL transaction; revalidate durable state under ordered row locks | Resolved |
| CR-14 | Medium | Offer creation screened rider capacity without explicitly locking the candidate rider row | 02, 04 | Lock the candidate rider row after order/session/offer rows, recheck capacity, and still recheck again at acceptance; see CR-16 for pending offers | Resolved |
| CR-15 | Low | A duplicated transaction-step number in the capacity-release sequence obscured the intended order | 02 | Restore sequential numbering in the capacity-release transaction | Resolved |
| CR-16 | High | Pending offers were ignored when choosing riders, so a burst piled onto the nearest rider | 01, 02, 04, 05, 09 | Count unexpired pending offers towards capacity when creating an offer | Resolved in v1.2 |
| CR-17 | High | A rider was never offered the same order twice, so an order could be stranded for good | 02, 04, 05, 09 | Add `search_round`; unique per `(order_id, search_round, rider_id)` | Resolved in v1.2 |
| CR-18 | High | Accepts inside the 30-second window failed if the last ping was over 60 seconds old | 02, 04, 09 | Remove the freshness check at acceptance | Resolved in v1.2 |
| CR-19 | High | Clients had no way to obtain a `menu_item_id` | 01, 06, 09 | Add the menu endpoint, default evaluation menus, and simplified evaluation order bodies | Resolved in v1.2 |
| CR-20 | High | New evaluation riders had no location, so dispatch could not see them | 06, 09 | Write their location to Redis on creation | Resolved in v1.2 |
| CR-21 | High | No plan for a public deployment | 07, 09 | Hosting requirements and IMP-049 | Resolved in v1.2 |
| CR-22 | Medium | Radius expansion waited for a retry per step | 04, 07 | Expand within one task; retry interval reduced to 5 seconds | Resolved in v1.2 |
| CR-23 | Medium | ETA throttling could hide changes for a minute or more | 05, 07 | Send ETA with every ping, in seconds and minutes | Resolved in v1.2 |
| CR-24 | Medium | Checking rider eligibility on every ping implied a PostgreSQL read | 01, 02, 05 | Cache the flag in `auth:active:{user_id}` | Resolved in v1.2 |
| CR-25 | Medium | AI support failed when the model was down, and nothing verified the status it stated | 06, 07 | Template fallback and status check | Resolved in v1.2 |
| CR-26 | Low | Error codes differed for unpaid and already-assigned orders | 03, 04, 06 | Use `PAYMENT_REQUIRED` and `ORDER_ALREADY_ASSIGNED` | Resolved in v1.2 |

Version 1.1 marked CR-01, CR-03, and CR-05 to CR-10 as resolved, but the changes had not been made in Documents 01, 02, 03, and 07. They were applied in v1.2.

## 5. Canonical v1 decisions

### 5.1 Redis key and channel names

Redis DB 0 is the application data-plane database. The v1 single-city deployment uses these exact logical names:

| Key/channel | Redis type | Purpose |
|---|---|---|
| `riders:geo:city` | GEO index | Searchable current rider positions |
| `riders:last_seen` | Sorted set | Rider ID scored by server-received epoch milliseconds |
| `rider:location:{rider_id}` | Hash | Latest location snapshot and receipt metadata |
| `tracking:rider:{rider_id}` | Pub/Sub channel | Rider location and stale-location events |
| `tracking:order:{order_id}` | Pub/Sub channel | Order status and assignment events |
| `auth:active:{user_id}` | String | Cached account-enabled flag, 30-second TTL |

The keys used by the GPS atomic update must be updated together. The v1 single-primary Redis deployment supports the Lua update. Before moving that script to Redis Cluster, key hash-slot placement must be redesigned so all keys touched by one script share a slot.

Celery uses its separate configured Redis URLs: broker DB 1 and optional result-backend DB 2. Do not put queue payloads into the location GEO structures.

### 5.2 PostgreSQL lock ordering

For transactions that touch dispatch-owned records, lock existing rows in this order:

1. `orders` row;
2. `dispatch_sessions` row, if present;
3. `dispatch_offers` row(s), if involved;
4. existing `rider_assignments` row(s), if involved;
5. `riders` row(s), ordered by rider ID if multiple rider rows are needed.

New assignment rows, order events, and outbox rows are inserted after the existing rows needed by the transaction have been locked. Payment processing locks `orders` before `payments` and does not acquire dispatch rows. Outbox claiming locks only outbox rows and must not then acquire business rows.

Redis freshness reads and external network calls happen before PostgreSQL business-row locks are acquired. No PostgreSQL lock is held while waiting for Redis, a push-notification provider, a routing provider, or an LLM.

### 5.3 Rider acceptance transaction and failure outcomes

The v1 acceptance flow is:

1. Authenticate the rider and verify that the URL rider ID matches the authenticated rider profile.
2. Do not check location age: the authenticated request itself proves the rider is online.
3. Start a PostgreSQL `READ COMMITTED` transaction.
4. Lock the order, dispatch session, offer, any existing active assignment row if one is found, and then the rider in the canonical order.
5. Revalidate order/session/offer state, rider eligibility, and rider capacity.
6. Only after all preconditions pass, transition the offer to `ACCEPTED`, create the active assignment, increment `active_order_count`, set the dispatch session to `ASSIGNED`, and insert events/outbox records in the same transaction.
7. Commit before returning success.

For offer creation, Redis candidate/freshness reads also happen before the PostgreSQL transaction. The transaction locks order, session, any existing pending offer row, and then the selected candidate rider row before rechecking durable eligibility and inserting the offer. Under the rider lock, an offer is created only if `active_order_count` plus unexpired pending offers is below capacity.

Controlled non-assignment outcomes are explicit:

| Condition | Offer result | Dispatch session | API result |
|---|---|---|---|
| Deadline has passed | `EXPIRED` | Return to `SEARCHING`; enqueue continuation | `409 OFFER_EXPIRED` |
| Rider is disabled/not accepting | `REJECTED`, safe reason | Return to `SEARCHING`; enqueue continuation | `409 RIDER_UNAVAILABLE` |
| Rider is full | `REJECTED`, reason `CAPACITY_REACHED` | Return to `SEARCHING`; enqueue continuation | `409 RIDER_CAPACITY_REACHED` |
| All checks pass | `ACCEPTED` | `ASSIGNED` | `200 OK` |

Acceptance never reads Redis, so a Redis outage cannot block a rider who already holds an offer. Once an assignment is committed, later offline detection does not silently cancel it or release capacity.

### 5.4 Canonical configuration names and v1 defaults

Document 07 owns the full environment-variable catalogue. The following names/defaults are the canonical set for the cross-document decisions reviewed here:

| Variable | v1 default | Notes |
|---|---:|---|
| `DISPATCH_INITIAL_RADIUS_M` | `3000` | Configurable assumption; metres |
| `DISPATCH_MAX_RADIUS_M` | `8000` | Configurable assumption; metres |
| `DISPATCH_RADIUS_EXPANSION_FACTOR` | `1.5` | Configurable assumption |
| `DISPATCH_CANDIDATE_BATCH_SIZE` | `100` | Tunable candidate batch |
| `DISPATCH_OFFER_TIMEOUT_SECONDS` | `30` | Required by brief |
| `DISPATCH_NO_CANDIDATE_RETRY_SECONDS` | `5` | Configurable retry interval |
| `RIDER_LOCATION_PING_INTERVAL_SECONDS` | `5` | Expected rider-app cadence; tolerate jitter |
| `RIDER_OFFLINE_SECONDS` | `60` | Required by brief |
| `RIDER_LOCATION_SWEEP_INTERVAL_SECONDS` | `5` | Cleanup cadence; candidate filter independently checks freshness |
| `RIDER_LOCATION_METADATA_TTL_SECONDS` | `300` | Retains last-known metadata; does not extend online status |
| `RIDER_LOCATION_MAX_ACCURACY_METERS` | `250` | Configurable quality threshold |
| `ETA_DEFAULT_SPEED_KMPH` | `20` | Approximation assumption |
| `ETA_ROAD_DISTANCE_MULTIPLIER` | `1.3` | Approximation assumption |
| `ETA_PICKUP_HANDLING_MINUTES` | `3` | Approximation assumption |
| `ETA_MIN_RECALC_INTERVAL_SECONDS` | `0` | Recalculate on every ping |
| `SSE_HEARTBEAT_INTERVAL_SECONDS` | `15` | Transport keepalive |
| `SSE_CLIENT_BUFFER_MAX_EVENTS` | `100` | Per-client backpressure guardrail |
| `SSE_MAX_CONNECTIONS_PER_PROCESS` | `1000` | Initial load-test guardrail, not a proven capacity claim |
| `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` | `300` | Configurable security default; validate against evaluator timestamps |

The test webhook secret must be set to `whsec_aiopen_r2_test` in the evaluation deployment. It is a supplied test credential, not a production secret.

### 5.5 Canonical migration sequence

The migration sequence in Document 02 is authoritative and is mirrored by Document 07:

```text
migrations/versions/
  0001_identity_and_profiles.py
  0002_catalog.py
  0003_orders_and_items.py
  0004_order_idempotency.py
  0005_payments_and_webhooks.py
  0006_dispatch.py
  0007_events_and_outbox.py
  0008_operations_support.py
  0009_constraint_and_index_review.py
  0010_accounts_and_approvals.py
  0011_storefront.py
  0012_pricing.py
```

Actual Alembic revision identifiers can differ from filename prefixes if the repository convention requires it, but the migration dependency order and resulting schema must match Document 02.

### 5.6 Documentation repository layout

The design documents are stored directly under the repository's `docs/` directory:

```text
docs/
  01-system-architecture.md
  02-database-design.md
  03-order-and-payment-lifecycle.md
  04-dispatch-engine-and-concurrency.md
  05-location-and-tracking.md
  06-api-contracts.md
  07-deployment-testing-and-operations.md
  08-architecture-consistency-review.md
  09-implementation-plan-and-backlog.md
```

This matches the links required by the README guidance in Document 07.

## 6. Confirmed consistency against the assignment brief

The following fixed requirements are represented consistently across the reconciled design:

| Brief requirement | Design contract | Where defined |
|---|---|---|
| `POST /api/orders` with `Idempotency-Key` | Customer-authenticated create; server-calculated total; scoped idempotency | 02, 03, 06 |
| `POST /api/orders/:id/status` | Authorized state transitions only | 03, 06 |
| `POST /api/riders/:id/location` | Authenticated rider; minimum payload `{lat, lng}`; Redis update | 05, 06 |
| `POST /api/riders/:id/offers/:offerId/accept` | Authenticated owner; valid pending offer; atomic assignment/capacity transaction | 04, 06 |
| `GET /api/orders/:id` | Includes `id`, `status`, and `total` | 06 |
| `GET /api/orders/:id/track` | SSE with snapshot and live events | 05, 06 |
| `POST /api/eval/actors` | Exact request/response field names; `ENABLE_EVAL_ENDPOINTS` gate | 06, 07 |
| `GET /api/riders/:id/offers` | `{"offers":[{"offer_id":"...","order_id":"..."}]}` | 02, 06 |
| `POST /api/payments/webhook` | Exact HMAC header shape, raw-body signing, test secret | 03, 06, 07 |
| OpenAPI at `/docs` | FastAPI Swagger UI generated from route schemas | 06, 07 |
| Riders offline after 60 seconds | Server-received time; candidate filter and sweeper | 04, 05 |
| No double assignment / no capacity overflow | PostgreSQL locks, partial unique index, transactional counter | 02, 04 |
| 200 orders / 100 riders simulator | Deterministic end-to-end simulator design | 07 |
| 300 orders / 100 riders in two minutes | Dispatch stress profile and invariant reporting | 04, 07 |

The URL templates in Markdown use OpenAPI notation such as `{id}` and `{offer_id}`. These are the same path segments as the brief's `:id` / `:offerId` notation; the actual route path must not change.

## 7. Important semantics that should not be confused

### 7.1 Duplicate webhook delivery versus replay attack

These are different cases:

- **Legitimate provider retry:** same event ID and same raw-body hash. Return a 2xx acknowledgement, but do not repeat the payment mutation or emit a second business event.
- **Old captured request:** timestamp outside the configured tolerance. Reject before processing.
- **Event ID reused with a different body:** reject as a conflict/security anomaly.
- **Different event ID attempting to pay an already-paid order:** do not create a second successful payment.

This preserves idempotent webhook delivery without accepting stale signed replays.

### 7.2 Payment status versus order status

A valid `payment.succeeded` webhook changes payment state only. The restaurant still performs `PLACED → ACCEPTED` after payment succeeds. A late payment success for a cancelled order records the captured payment and creates refund-required work; it never resurrects or dispatches the cancelled order.

### 7.3 Pending offers versus rider capacity

Only a committed `rider_assignments` row in `ASSIGNED` or `PICKED_UP` changes `active_order_count`. When creating an offer, unexpired pending offers are added to that count so one rider is not sent more offers than they have free slots. Acceptance rechecks the counter under the rider row lock.

### 7.4 Redis location versus durable assignment

Redis GEO is for candidate discovery and fresh location snapshots. PostgreSQL owns rider capacity, offer history, assignments, orders, and payments. Losing Redis can temporarily stop dispatch/tracking freshness, but it must not erase or rewrite a committed assignment.

### 7.5 Tracking delivery guarantees

Redis Pub/Sub is transient. SSE sends an initial current snapshot, streams new location/status/assignment/ETA updates, and sends a fresh snapshot on reconnect. The system does not promise replay of every intermediate GPS ping.

## 8. Remaining assumptions requiring confirmation

These are not cross-document contradictions. They are underspecified by the original brief and must remain visible as assumptions until the evaluator or product owner confirms them.

| ID | Assumption / open point | Current v1 treatment | What to verify |
|---|---|---|---|
| OA-01 | Webhook `data.amount` unit | Same unit as the API's `total` (major units), converted exactly to paise | A test harness can only echo `total`, so this needs no further confirmation unless a fixed amount is sent |
| OA-02 | Webhook timestamp tolerance | Default 300 seconds; configurable | Confirm the evaluator uses a current timestamp or configure tolerance to its documented test window without disabling replay protection |
| OA-03 | Cancellation policy | Customer can cancel while `PLACED`; restaurant/admin can cancel `ACCEPTED` or `READY` before pickup; no ordinary cancellation after pickup | Confirm business policy; the brief says cancellation rules exist but does not define actors/stages |
| OA-04 | Dispatch radius and expansion | Start at 3 km, expand deterministically up to 8 km | Treat as tunable policy; not an evaluator-fixed value |
| OA-05 | ETA quality | Distance/speed approximation with pickup buffer and road-distance multiplier | Confirm only that ETA is sensible; no route provider is mandated |
| OA-06 | Rider notification channel | Required offers API is the contract; push provider is optional | Do not make dispatch correctness depend on an external push-notification service |
| OA-07 | AI provider/model | Provider adapter; deterministic fake tools/provider in CI; real LLM provider configured separately | Select provider/model and deployment credentials during implementation |
| OA-08 | AI response policy | Backend tools are the only source of order state/location; no direct model database access | Define tool schemas and authorization tests before connecting a live LLM |
| OA-09 | Admin overrides | Explicit audited admin service action; ordinary actor checks remain strict | Confirm which override operations, if any, are actually required by product |
| OA-10 | Evaluation actor safety limits | Configurable upper bounds; never silently truncate requested actor counts | Ensure limits support 100 riders, 300 orders, and the simulator profile |
| OA-11 | SSE authentication in browser | Fetch-streaming with bearer header or secure HttpOnly cookie; do not put long-lived JWT in URL | Choose one client integration before frontend/demo work |

### 8.1 Amount handling must stay isolated

Because the problem statement gives an example amount but does not define the currency-unit convention, conversion belongs in one payment-provider adapter function. Do not scatter `* 100` operations through route handlers or repository code. Tests should cover the confirmed major/minor convention and exact decimal conversion.

### 8.2 Cancellation policy remains an explicit assumption

Do not silently broaden customer cancellation to `ACCEPTED` or `READY`, or allow ordinary cancellation after `PICKED_UP`, unless the business policy is confirmed and the state machine, API matrix, assignment release, refund events, and tests are updated together.

## 9. Final design invariants

Implementation must preserve these invariants regardless of internal refactoring:

1. One idempotency key in one customer scope creates at most one order for one request payload.
2. Reusing an idempotency key with a different payload is rejected.
3. Order and payment status are independent state dimensions.
4. Restaurant acceptance is impossible before payment success.
5. Order transitions are legal, authorized, and transactional.
6. A READY order has at most one dispatch session.
7. An order has at most one pending dispatch offer at a time.
8. A rider is not offered the same order twice in one search round.
9. An offer can reach only one terminal outcome.
10. A rider cannot accept an expired offer.
11. An order can have at most one active assignment.
12. A rider's active assignment count never exceeds capacity.
13. An offer is created only if the rider's active assignments plus unexpired pending offers are below capacity.
14. Capacity is released exactly once on assignment completion/cancellation.
15. A rider whose last ping is over 60 seconds old is excluded from new offers, but may accept an unexpired offer they already hold.
16. Redis GEO and Pub/Sub never override PostgreSQL business state.
17. Important committed state changes have transactional outbox intent.
18. Queue consumers tolerate at-least-once delivery.
19. Customer tracking is authorized and reconnects from a fresh snapshot.
20. AI support answers only from authorized backend tool results.

## 10. Design-freeze checklist

Before implementation begins, the team should acknowledge:

- [ ] Documents 01–07 are at version 1.2 and use this reconciled baseline.
- [ ] The Redis keys/channels in Section 5.1 are the only canonical v1 names.
- [ ] The row-lock order in Section 5.2 is followed by every transaction path.
- [ ] Location age is checked when offering, not when accepting (CR-18).
- [ ] The amount-unit convention is verified or kept isolated/configurable until verified.
- [ ] The webhook timestamp tolerance is configured for the evaluator without disabling stale-replay rejection.
- [ ] The cancellation assumptions are accepted for v1 or explicitly changed across all affected documents.
- [ ] Environment variables and defaults are sourced from Document 07 and `.env.example` is generated from that list.
- [ ] Alembic migration order follows Document 02.
- [ ] Fixed evaluator endpoint paths and response shapes are protected by contract tests.
- [ ] The repository uses the flat `docs/` layout in Section 5.6.

## 11. Change control

When an implementation decision changes a cross-document contract:

1. Update the owning detailed document first.
2. Update every dependent document listed in Section 3.
3. Update this decision register if the change alters a cross-document decision or resolves an open assumption.
4. Update API contract tests, database migration tests, and operational configuration as applicable.
5. Record the reason and date in the relevant document's change history.

Do not make an implementation-only exception to a fixed evaluator endpoint or a correctness invariant without updating the design and tests.

---

## 12. Change history

| Version | Date | Changes |
|---|---|---|
| 1.0 | 21 December 2026 | Initial cross-document review; reconciled Redis key/channel names, configuration contract, lock ordering, acceptance-time freshness, migration sequence, and documentation paths; recorded remaining assumptions. |
| 1.1 | 21 December 2026 | Reconciled database Redis-key inventory, explicit outside-lock Redis discovery, candidate rider-row locking at offer creation, expired-pending-offer recovery, acceptance lock order, and capacity-release transaction numbering. |
| 1.2 | 25 December 2026 | Review against the brief: added CR-16 to CR-26, and applied the v1.1 changes that had been recorded but not made. |

**End of Document 08 — Architecture Consistency Review.**
