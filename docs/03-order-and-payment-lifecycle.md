# Tomato Live — Order & Payment Lifecycle Design

| Field | Value |
|---|---|
| Document ID | TML-LIFE-003 |
| Version | 1.2 |
| Status | Implemented; where they differ, the code decides |
| Date | 21 December 2026 |
| Scope | Order lifecycle, payment lifecycle, state transitions, cancellation, webhook processing, and related transactional behaviour |
| Related documents | `01-system-architecture.md`, `02-database-design.md`, `04-dispatch-engine-and-concurrency.md`, `05-location-and-tracking.md`, `06-api-contracts.md`, `07-deployment-testing-and-operations.md` |

---

## 1. Purpose

This document specifies how an order and its associated payment move through their lifecycles in Tomato Live. It defines the allowed states, transition rules, authorized actors, preconditions, transactional side effects, cancellation behaviour, webhook verification, idempotency, and failure handling.

The document is intended to be an implementation contract for the Order and Payment modules. It complements the PostgreSQL schema in `02-database-design.md`; it does not redefine the table catalogue. If implementation requires a schema change, the database design document and its migrations must be updated together.

The central design rule is:

> **Order status and payment status are separate state dimensions. Payment success is a prerequisite for restaurant acceptance, but payment success does not itself accept the order.**

This distinction prevents a payment-provider callback from bypassing the restaurant workflow.

## 2. Scope and requirements traceability

This design addresses these requirements from the brief:

- `POST /api/orders` creates an order and must support the `Idempotency-Key` header.
- `POST /api/orders/{id}/status` permits only valid state transitions.
- `GET /api/orders/{id}` returns the order and includes `id`, `status`, and `total`.
- `POST /api/payments/webhook` verifies the required HMAC signature and processes the payment event idempotently.
- An order must not transition to `ACCEPTED` until payment succeeds.
- Duplicate requests and repeated webhooks must not repeat business effects.
- Events required by asynchronous consumers must be written reliably through the transactional outbox.

Dispatch offer mechanics, rider selection, and the detailed assignment algorithm are specified in `04-dispatch-engine-and-concurrency.md`. This document defines the order/payment integration points with dispatch.

## 3. Domain concepts and status ownership

### 3.1 Order

An order represents the customer's purchase and delivery request. The `orders` row is the authoritative record for its commercial and delivery lifecycle.

The order lifecycle states are exactly:

- `PLACED`
- `ACCEPTED`
- `READY`
- `PICKED_UP`
- `DELIVERED`
- `CANCELLED`

The state name is not a payment indicator. In particular, `PLACED` can mean that the order has been created and is awaiting payment confirmation.

### 3.2 Payment

A payment row represents a payment attempt against an order. The order also stores a convenient current `payment_status` value, which is updated in the same transaction as the accepted payment outcome.

The initial payment states are:

- `PENDING`
- `SUCCEEDED`
- `FAILED`
- `REFUNDED`

Each order has exactly one payment row. Trying again uses the same row, and with Razorpay the same Razorpay order. The schema also allows at most one successful or refunded payment per order.

`REFUNDED` means the provider confirmed the refund (Section 9.11). Until then a cancelled, paid order stays `SUCCEEDED`.

### 3.3 Dispatch and assignment

Dispatch is a separate lifecycle from the order lifecycle. An order becomes eligible for dispatch only after it is `READY`. A dispatch session and dispatch offers record rider-search activity. A rider assignment records the rider selected for the order.

A dispatch offer being created or accepted does not replace the order's status. The order remains `READY` until the food is actually picked up.

### 3.4 State ownership

| State/data | Authoritative owner | Notes |
|---|---|---|
| Order status | Order module / PostgreSQL | Only Order service transitions it |
| Payment attempt status | Payment module / PostgreSQL | Updated only through validated payment operations |
| Order payment status | Payment module / PostgreSQL | Projection of accepted payment outcome; updated transactionally |
| Dispatch session and offer status | Dispatch module / PostgreSQL | Detailed rules in dispatch design |
| Rider assignment status | Dispatch/Rider workflow / PostgreSQL | Updated transactionally with order and capacity |
| Customer-facing progress | Timestamps on the order | `order_events` is the internal history; no endpoint returns it |

## 4. Lifecycle overview

### 4.1 End-to-end order lifecycle

```mermaid
stateDiagram-v2
    [*] --> PLACED: Customer creates order
    PLACED --> ACCEPTED: Restaurant accepts after payment succeeds
    ACCEPTED --> READY: Restaurant marks food ready
    READY --> PICKED_UP: Assigned rider confirms pickup
    PICKED_UP --> DELIVERED: Assigned rider confirms delivery

    PLACED --> CANCELLED: Customer, restaurant, or admin cancellation; timeout
    ACCEPTED --> CANCELLED: Restaurant or admin cancellation; timeout
    READY --> CANCELLED: Restaurant or admin cancellation; timeout without a rider

    DELIVERED --> [*]
    CANCELLED --> [*]
```

There is no ordinary transition out of `DELIVERED` or `CANCELLED`. These are terminal order states.

### 4.2 Independent payment lifecycle

```mermaid
stateDiagram-v2
    [*] --> PENDING: Payment attempt created
    PENDING --> SUCCEEDED: Valid payment.succeeded webhook
    SUCCEEDED --> REFUNDED: Confirmed refund outcome
    REFUNDED --> [*]
```

`payment.failed` is not supported. `FAILED` exists in the schema, but nothing sets it; an unpaid order stays `PENDING` until it times out (Section 8.8).

### 4.3 Combined order/payment examples

| Order status | Payment status | Meaning | Restaurant can accept? |
|---|---|---|---|
| `PLACED` | `PENDING` | Order created; awaiting payment | No |
| `PLACED` | `SUCCEEDED` | Payment confirmed; awaiting restaurant action | Yes |
| `ACCEPTED` | `SUCCEEDED` | Restaurant accepted the paid order | Already accepted |
| `READY` | `SUCCEEDED` | Food prepared; dispatch can begin | Already accepted |
| `PICKED_UP` | `SUCCEEDED` | Rider has collected the order | Already accepted |
| `DELIVERED` | `SUCCEEDED` | Delivery completed | Already accepted |
| `CANCELLED` | `PENDING` | Order cancelled before payment outcome arrived | No |
| `CANCELLED` | `SUCCEEDED` | Payment succeeded, but order was already cancelled | No; the worker refunds it |
| `CANCELLED` | `REFUNDED` | The refund is confirmed | No |

A cancelled order must never be resurrected by a late payment webhook.

## 5. Order creation lifecycle

### 5.1 Request contract

Required endpoint:

```http
POST /api/orders
Authorization: Bearer <customer-jwt>
Idempotency-Key: <client-generated-unique-key>
Content-Type: application/json
```

Illustrative request:

```json
{
  "restaurant_id": "<restaurant-uuid>",
  "items": [
    {
      "menu_item_id": "<menu-item-uuid>",
      "quantity": 2
    }
  ],
  "delivery_address": {
    "address": "Example delivery address",
    "lat": 17.3900,
    "lng": 78.4900
  },
  "customer_note": "Please call on arrival"
}
```

The exact fields and limits are in `06-api-contracts.md`.

The client must not be allowed to determine the authoritative price. The server reads menu-item prices and calculates item subtotals, delivery fee, taxes, and final total using configured pricing rules.

### 5.2 Creation preconditions

Before creating the order, the service must establish:

1. The caller is authenticated and has role `CUSTOMER`.
2. The `Idempotency-Key` header is present, non-empty, and within the documented length limit.
3. The restaurant exists and is active/accepting orders.
4. At least one line item is present.
5. Every quantity is a positive bounded integer.
6. Every menu item exists, belongs to the requested restaurant, and is available for ordering.
7. Delivery coordinates are within valid latitude/longitude ranges.
8. The delivery address snapshot is sufficiently complete for the API's validation rules.
9. All monetary calculations use integer minor units; floating-point arithmetic is not used for persisted totals.

### 5.3 Idempotency-key behaviour

The idempotency scope is the authenticated customer plus the supplied key:

```text
(customer_id, idempotency_key)
```

The service computes a SHA-256 hash of the validated request. It covers every accepted field, including options, coupon, and `expected_total`; the order of the items does not matter. Server-derived prices and timestamps are not part of it.

Expected behaviour:

| Situation | Result |
|---|---|
| First request with a new key | Create order and store response snapshot |
| Retry with same key and same normalized request | Return original response; do not create another order/payment attempt |
| Reuse same key with a different request hash | Reject with `409 IDEMPOTENCY_CONFLICT` |
| Two same-key requests arrive concurrently | Database uniqueness serializes the insert; only one order is created |
| First transaction rolls back | No completed idempotency record or order remains; a retry can create it |

The idempotency record, order, order items, initial payment attempt, initial order event, and relevant outbox event must be committed in one transaction. The idempotency response snapshot must be populated before commit.

### 5.4 Creation transaction

Transaction sequence:

1. Begin transaction.
2. Attempt to insert `(customer_id, key, request_hash)` into `idempotency_keys`.
3. If the key already exists, compare the stored request hash. Return the original response when equal; raise an idempotency conflict when different. Do not proceed to create another order.
4. Validate and lock/read the required menu and restaurant data consistently enough to calculate a stable price snapshot.
5. Insert the order with `status = PLACED` and `payment_status = PENDING`.
6. Insert immutable `order_items` price/name snapshots.
7. Insert the initial `payments` row with `status = PENDING`, `amount_minor = orders.total_minor`, and the order currency.
8. Insert an `ORDER_CREATED` order event with `actor_type = CUSTOMER`.
9. Insert any required outbox event, such as an order-created notification or payment-workflow event. This event must not accept the order or begin rider dispatch.
10. Build the response containing at least `id`, `status`, and `total`.
11. Store the original response status/body in the idempotency record.
12. Commit.

If any operation fails before commit, the entire transaction rolls back.

### 5.5 Creation response

The response is the full order (Document 06, Section 10.3). These three fields are always present:

```json
{
  "id": "<order-uuid>",
  "status": "PLACED",
  "total": 500.00
}
```

`total` is a JSON number in rupees, derived from `total_minor`; the database stores integer minor units.

A successful order-creation response means that the order has been durably created. It does **not** mean that payment succeeded or that the restaurant accepted the order.

### 5.6 Payment initiation boundary

The required brief specifies the payment webhook but does not require a payment-intent creation endpoint or a real payment-provider checkout integration. Order creation creates a `PENDING` payment. The mock provider/test harness can then deliver the signed `payment.succeeded` webhook.

With Razorpay keys set, `POST /api/payments/checkout` starts a real checkout in test mode (Section 9.10) without changing the order state machine. It must not directly set order status to `ACCEPTED`.

### 5.7 What an order costs

`app/modules/pricing/bill.py` works out every bill in whole paise. `POST /api/orders/quote` and
`POST /api/orders` run the same steps, so the total shown is the total charged. The client sends the
total it showed as `expected_total`; if a price has changed since, the order is refused with
`PRICE_CHANGED` instead of charging something else.

| Line | Rule |
|---|---|
| Food | Dish price plus its chosen sizes and add-ons, times the quantity |
| Delivery fee | `DELIVERY_FEE_BASE_MINOR` covers the first `DELIVERY_FEE_INCLUDED_M`, then `DELIVERY_FEE_PER_KM_MINOR` for each kilometre started, by straight-line distance |
| Discount | One coupon: a percentage (with an optional cap), an amount, or free delivery. At least 1 rupee of food is always paid for |
| GST | `FOOD_TAX_PERCENT` on the food after the discount, `DELIVERY_TAX_PERCENT` on the delivery fee after the discount; each rounded half up |

The defaults of 5% and 18% follow the rates widely reported since September 2025. An accountant must
confirm them, and how a platform-funded coupon affects the taxable amount, before real sales.

**Sizes and add-ons** live with the dish. The server checks each group's least and most choices and
that every chosen option is on sale. The order keeps the names and prices, so later menu changes do
not alter it.

**Coupons** are never counted down. Uses are counted from orders that were not cancelled, so a
cancellation gives the use back. While an order is created, the customer and then the coupon row are
locked, so parallel orders cannot take the last use twice, nor use two first-order coupons. Terms
cannot be edited, only stopped or restarted, and both are in the audit log.

**Evaluation accounts** have no sign-in session. They pay the menu price without fee or tax, so
harness runs do not depend on where it places its actors.

## 6. Restaurant acceptance and preparation lifecycle

Operations staff may make every change in Sections 6 and 7 too; these are recorded as overrides.

### 6.1 `PLACED -> ACCEPTED`

**Actor:** The restaurant user associated with the order's `restaurant_id`.

**Preconditions:**

- Order exists.
- Caller is authenticated as a restaurant user.
- Restaurant profile belongs to the caller.
- Order belongs to that restaurant.
- Current order status is `PLACED`.
- `orders.payment_status = SUCCEEDED`.
- The order is not cancelled.

**Transactional effects:**

1. Lock the order row with `SELECT ... FOR UPDATE`.
2. Verify restaurant ownership and all preconditions inside the transaction.
3. Set `status = ACCEPTED`, `accepted_at = clock_timestamp()`, and increment `version`.
4. Append a `STATUS_CHANGED` order event with previous status `PLACED`, new status `ACCEPTED`, and actor type `RESTAURANT`.
5. Insert an `ORDER_ACCEPTED` outbox event for live tracking.
6. Commit.

**Forbidden behaviour:**

- Customer cannot accept an order.
- Rider cannot accept an order on behalf of the restaurant.
- Payment webhook cannot set this state.
- Restaurant cannot accept an order whose payment is `PENDING`, `FAILED`, or `REFUNDED`.

If payment is still pending, return a conflict such as `PAYMENT_REQUIRED` (HTTP 409). Do not change order status or create an acceptance event.

### 6.2 `ACCEPTED -> READY`

**Actor:** The restaurant user associated with the order.

**Preconditions:**

- Caller owns the restaurant associated with the order.
- Current order status is `ACCEPTED`.
- Payment status remains `SUCCEEDED`.

**Transactional effects:**

1. Lock the order row.
2. Verify ownership, current status, and payment status.
3. Set `status = READY`, `ready_at = clock_timestamp()`, and increment `version`.
4. Append the `STATUS_CHANGED` order event.
5. Create exactly one `dispatch_sessions` row for the order with its initial state (for example `SEARCHING`). The unique `dispatch_sessions.order_id` constraint makes this idempotent.
6. Insert the `ORDER_READY` outbox event.
7. Commit.

The HTTP request returns after the transaction commits. It does not search for riders or wait for an offer. The outbox publisher subsequently makes the dispatch job available to the worker.

### 6.3 Restaurant duplicate requests

A request to set an order to the same current status can be treated as an idempotent no-op: return the current order representation without writing a duplicate status event or repeating side effects.

A request to move the order backwards or skip a state is not idempotent and must be rejected with `409 INVALID_STATE_TRANSITION`.

## 7. Rider pickup and delivery lifecycle

### 7.1 `READY -> PICKED_UP`

**Actor:** Orders placed with a normal sign-in have codes: the restaurant hands over with the rider's pickup code (Section 7.4). Evaluation orders have no codes, and the assigned rider makes this change.

**Preconditions:**

- The caller is the order's restaurant with the correct code, or, without codes, the rider of the active assignment.
- Order status is `READY`.
- There is exactly one active assignment for the order.
- Assignment status is `ASSIGNED`.

**Transactional effects:**

1. Lock the order row.
2. Lock the active assignment row.
3. Verify the caller, and the code if the order uses codes.
4. Set order status to `PICKED_UP`, set `picked_up_at`, and increment order version.
5. Set assignment status to `PICKED_UP` and set its `picked_up_at` timestamp.
6. Append the order status event and insert an `ORDER_PICKED_UP` outbox event.
7. Commit.

The assignment remains active and continues to consume one unit of rider capacity after pickup.

### 7.2 `PICKED_UP -> DELIVERED`

**Actor:** The rider assigned to this order, with the customer's delivery code if the order uses codes (Section 7.4).

**Preconditions:**

- Authenticated rider matches the active assignment.
- Order status is `PICKED_UP`.
- Assignment status is `PICKED_UP`.

**Transactional effects:**

1. Lock the order row.
2. Lock the assignment row.
3. Lock the rider row.
4. Verify actor ownership and current states.
5. Set order status to `DELIVERED`, set `delivered_at`, and increment order version.
6. Set assignment status to `COMPLETED` and set `completed_at`.
7. Decrement `riders.active_order_count` exactly once.
8. Append the order event and insert an `ORDER_DELIVERED` outbox event.
9. Commit.

The active assignment state transition and rider counter decrement must be in the same transaction. A repeated delivery request must not decrement capacity again.

### 7.3 Pickup/delivery idempotency

If the same actor repeats a request whose target status already equals the current status, the API returns the current state without writing another event or repeating counter updates. If the order has already progressed to a later state, a stale request to set an earlier state must return a conflict; it must never move the order backwards.

A rider who is not the assigned rider receives `403 FORBIDDEN`. The implementation must not reveal another rider's private assignment information unnecessarily.

### 7.4 Handover codes

An order created by a signed-in customer gets two different random 4-digit codes. Orders of the evaluation hook, and those created before codes existed, have none and follow 7.1 and 7.2 unchanged.

- **Pickup:** only the assigned rider sees the code, while the order is `READY`. The restaurant submits it, which performs the transaction of 7.1 with the restaurant as actor. The rider cannot set `PICKED_UP` themself.
- **Delivery:** only the customer sees the code, while the order is `PICKED_UP`. The rider submits it with `DELIVERED`.
- **Guessing:** codes are checked under the order's row lock, and each failure is committed. The fifth in a row blocks both codes for 5 minutes. A correct code resets the count.
- **Lost code:** operations staff can still set either status.

### 7.5 Messages and calls

The customer and the currently assigned rider can write to each other and see each other's first name and phone number while the assignment is active. When it ends, the rider loses access, the customer keeps the messages, and neither sees the number any more. Nobody else can read them.

## 8. Cancellation policy

The original brief says cancellation rules must exist but does not define the full business policy. This is the policy. If it changes, update this document, `02-database-design.md`, the API contract, and the tests together.

### 8.1 Authorized cancellation matrix

| Current order status | Customer | Restaurant owner | Admin | Rider |
|---|---|---|---|---|
| `PLACED` | May cancel | May cancel (decline) | May cancel | Cannot cancel |
| `ACCEPTED` | Cannot cancel | May cancel | May cancel | Cannot cancel |
| `READY` | Cannot cancel | May cancel | May cancel | Cannot cancel |
| `PICKED_UP` | Cannot use ordinary cancellation | Cannot use ordinary cancellation | Cannot cancel; may mark it delivered | Cannot use ordinary cancellation |
| `DELIVERED` | Cannot cancel | Cannot cancel | No ordinary cancellation | Cannot cancel |
| `CANCELLED` | Already terminal | Already terminal | Already terminal | Already terminal |

A restaurant declines a new order by cancelling it while `PLACED`. The system itself also cancels orders that wait too long (Section 8.8). Normal cancellation is not allowed after pickup. `orders.cancelled_by` records which of them it was: `CUSTOMER`, `RESTAURANT`, `ADMIN`, or `SYSTEM`.

### 8.2 Cancellation request

The required status endpoint can accept a target of `CANCELLED`, with an optional cancellation reason. Illustrative payload:

```json
{
  "status": "CANCELLED",
  "reason": "Restaurant cannot fulfil the order"
}
```

The reason has at most 500 characters. Unknown fields are ignored.

### 8.3 Cancellation transaction for `PLACED`

For a customer, restaurant, or admin cancellation while `PLACED`:

1. Lock the order row.
2. Verify the caller is authorized for this order and current status is `PLACED`.
3. Set order status to `CANCELLED`, set cancellation fields, and increment version.
4. Append `ORDER_CANCELLED` order event.
5. Insert `ORDER_CANCELLED` outbox event.
6. If the payment is `SUCCEEDED`, set its `refund_status` to `PENDING` and emit `REFUND_REQUIRED` (Section 9.11).
7. Commit.

A pending payment is not labelled `FAILED` merely because the order was cancelled. It stays pending unless a valid success arrives. A late success is recorded and refunded by the worker; it never reopens the order.

### 8.4 Cancellation transaction for `ACCEPTED`

For restaurant/admin cancellation while `ACCEPTED`:

1. Lock the order row.
2. Verify actor authority and current order state.
3. Set status to `CANCELLED`, set cancellation metadata, and increment version.
4. Append cancellation event and outbox event.
5. If payment status is `SUCCEEDED`, set the payment's `refund_status` to `PENDING` and emit `REFUND_REQUIRED` (Section 9.11). Do not mark payment `REFUNDED` without confirmed refund execution.
6. Commit.

There should not normally be a rider assignment while the order is `ACCEPTED`, because dispatch begins after `READY`. Cancelling closes any offer and assignment it finds, whatever the status.

### 8.5 Cancellation transaction for `READY`

For restaurant/admin cancellation while `READY`:

1. Lock the order row.
2. Lock the dispatch session, if present.
3. Lock any pending offer and active assignment records in the documented lock order.
4. Verify actor authority and that order has not advanced to `PICKED_UP`.
5. Set order status to `CANCELLED` and record cancellation metadata.
6. If there is a pending offer, change it to `CANCELLED` so it cannot be accepted.
7. If an accepted offer created an active assignment that is not picked up, mark the assignment `CANCELLED` and decrement the rider's active-order counter exactly once.
8. Set the dispatch session to `CANCELLED`.
9. Append cancellation event and insert outbox event.
10. If payment succeeded, emit `REFUND_REQUIRED` so the worker refunds it.
11. Commit.

The offer history is retained. An offer that was already `ACCEPTED` remains historically accepted; the assignment is separately marked `CANCELLED` to represent its later release.

### 8.6 Cancellation racing with rider acceptance

Cancellation and rider acceptance both lock the order first and must follow the documented lock order.

- If cancellation obtains the order lock first, it marks the order `CANCELLED`; the later rider acceptance sees a terminal order and fails.
- If rider acceptance obtains the order lock first and commits the assignment, cancellation subsequently sees the accepted active assignment, cancels it (provided pickup has not occurred), and releases capacity in the same transaction.
- If pickup commits first, ordinary cancellation is no longer permitted.

No interleaving may leave a cancelled order with a live pending offer or active pre-pickup assignment.

### 8.7 Post-pickup incidents and refunds

A `PICKED_UP` order cannot be cancelled. Lost food, an unreachable customer, and other problems after pickup are not covered: there is no incident workflow, and staff can only mark the order delivered.

### 8.8 Preparation time and orders that wait too long

Accepting an order promises when the food will be ready: `ready_by` is the acceptance time plus `preparation_minutes` from the request, or the restaurant's own usual time without it. The promise does not change afterwards. Customers see it, and a kitchen is late when it is missed (Document 06, Section 16.5).

A scheduled task, `orders.cancel_overdue`, runs every 10 seconds and cancels orders nobody is moving:

| Waiting for | Limit | Setting |
|---|---|---|
| Payment | 15 minutes from ordering | `ORDER_PAYMENT_TIMEOUT_MINUTES` |
| The restaurant's answer | 10 minutes from payment | `ORDER_ACCEPT_TIMEOUT_MINUTES` |
| The food | 60 minutes past `ready_by` | `ORDER_PREPARATION_GRACE_MINUTES` |
| A rider, once the food is ready | 45 minutes | `ORDER_RIDER_SEARCH_TIMEOUT_MINUTES` |

- Each order is cancelled in its own transaction, with the same steps as any other cancellation: a paid order records `REFUND_REQUIRED`, and an open offer is closed.
- The rule is checked again after taking the order's lock, so an acceptance at the last moment either wins completely or loses completely. Running the task twice at once is safe.
- An order with a rider is never timed out, because someone may be holding the food. Operations marks it late, and staff can cancel it before pickup or mark it delivered.
- Payment that arrives after the timeout follows Section 9.8.

## 9. Payment creation and processing

### 9.1 Initial payment attempt

Order creation inserts one `payments` row:

- `order_id` = newly created order ID;
- `provider` = `razorpay` or `tomato_mock` (Section 9.10);
- `amount_minor` = `orders.total_minor`;
- `currency` = order currency;
- `status` = `PENDING`.

The initial attempt and order creation are committed atomically.

The order stays `PLACED` and cannot be accepted until the payment succeeds. Trying again uses the same payment row.

### 9.2 Required webhook contract

Endpoint:

```http
POST /api/payments/webhook
X-Signature: t=<unix-seconds>,v1=<hex-hmac-sha256>
Content-Type: application/json
```

Required payload shape:

```json
{
  "id": "evt_123",
  "type": "payment.succeeded",
  "data": {
    "order_id": "<order-uuid>",
    "amount": 500
  }
}
```

The deployment must use the exact evaluation secret:

```env
PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test
```

The secret must be supplied through deployment configuration and must not be committed to the public repository as a general-purpose production credential. The value above is the test-specific contract supplied by the assignment.

### 9.3 Amount convention

The brief supplies an `amount` field but does not explicitly state its unit or currency representation. The contract is:

- Order currency is initially `INR`.
- Webhook `data.amount` is expressed in major currency units (rupees), so `500` means ₹500.00.
- The webhook amount is parsed as an exact decimal and converted to paise/minor units without binary floating-point arithmetic.
- More than two decimal places are rejected for INR.
- The converted amount must exactly match the pending payment's `amount_minor` and the order's `total_minor`.

The amount uses the same unit as the API's `total`, because `total` is the only price a client or test harness can see. A caller that echoes `total` back as `amount` therefore always matches. Conversion stays in one payment-provider adapter.

The mock webhook has no currency field; its amounts are in INR. Razorpay payments are checked for currency as well.

### 9.4 Signature verification algorithm

The HMAC input is the exact original request body, not a re-serialized JSON object.

Given:

- `secret`: UTF-8 bytes of `PAYMENT_WEBHOOK_SECRET`;
- `t`: the exact decimal Unix-seconds value parsed from the signature header;
- `raw_body`: the original HTTP request body bytes;

construct:

```text
signed_payload = ASCII(t) + b"." + raw_body
expected = HMAC-SHA256(secret, signed_payload)
```

The `v1` value is the hexadecimal encoding of the expected digest.

Verification sequence:

1. Read and retain raw request body bytes before JSON parsing.
2. Parse `X-Signature`; require a valid `t` and `v1` field.
3. Validate that `t` is an integer Unix timestamp.
4. Reject timestamps outside a configured tolerance. The initial default is 300 seconds in either direction; keep it configurable for tests and deployment.
5. Recompute HMAC-SHA256 from the exact raw bytes.
6. Compare the hexadecimal signature using a constant-time comparison such as `hmac.compare_digest`.
7. Only after successful signature and timestamp verification, parse and validate the JSON payload.

Do not log the webhook secret, complete signature, or other secret material. The exact signature verification logic should be unit-tested against independently generated test vectors.

### 9.5 Webhook parsing and validation

After signature verification, validate:

- `id` exists, is a non-empty provider event identifier, and is within a configured length limit;
- `type` equals `payment.succeeded` for the required success flow;
- `data.order_id` is a valid order identifier;
- `data.amount` is present, finite, non-negative, and exactly representable in the expected minor unit;
- the referenced order exists;
- amount matches the expected payment amount.

If the payment is already settled, or belongs to Razorpay, the event is recorded as `IGNORED` and answered with 200.

Unknown event types get `422 VALIDATION_ERROR`.

### 9.6 Atomic webhook transaction

Once signature and payload validation pass, use one database transaction:

1. If the event ID is already known, compare its stored payload hash with the current raw-body hash:
   - same event ID and same hash: return a duplicate acknowledgement without repeating business effects;
   - same event ID and different hash: reject as an event-ID collision/security anomaly and log safely.
2. Lock the order row; an unknown order is `404`.
3. Insert `webhook_events` using the provider event ID, provider name, event type, related order ID, raw-body SHA-256 hash, signature timestamp, and initial processing metadata.
4. Check the amount.
5. Lock the payment row and check that it is still open.
6. If the target payment is `PENDING`, set it to `SUCCEEDED` and set `succeeded_at`.
7. Update `orders.payment_status = SUCCEEDED` in the same transaction.
8. Append a payment-related order event with `actor_type = PAYMENT_PROVIDER`; include event ID and amount in bounded metadata.
9. Insert a `PAYMENT_SUCCEEDED` outbox event.
10. If the order is already `CANCELLED`, do not change its order status. Record the payment success, set `refund_status` to `PENDING`, and insert a `REFUND_REQUIRED` outbox event instead of resurrecting the order.
11. Mark the webhook event `PROCESSED` or `IGNORED` and set `processed_at`.
12. Commit.

The `webhook_events` insert and the payment/order changes must commit together. If a transient database or infrastructure error prevents the transaction from completing, roll back the event insert and return a retryable server error so the provider can retry.

### 9.7 Duplicate webhook semantics

There are two duplicate cases:

**Exact delivery retry:** Same event ID and same raw-body hash. Return a success acknowledgement (HTTP 200 with `duplicate: true`) and do not update payment/order rows or emit a second business event.

**Event ID reused with changed payload:** Same event ID but a different raw-body hash. Do not process it. Treat it as a security or provider-integrity anomaly and return `409 WEBHOOK_EVENT_CONFLICT`.

A second, different event ID that attempts to mark an already-succeeded order payment as paid must not create another successful payment. The successful-payment partial unique index and payment/order transaction guard against this. Such an event is recorded as `IGNORED` and answered with 200 and `processed: false`, without emitting a second `PAYMENT_SUCCEEDED` event.

### 9.8 Late payment success after cancellation

A valid provider success event can arrive after the customer/admin has cancelled a `PLACED` order, because provider processing and cancellation may race.

The payment fact must not be discarded: if the provider confirms that money was captured, record the payment as `SUCCEEDED`. However:

- keep the order `CANCELLED`;
- do not emit `ORDER_ACCEPTED`;
- do not create a dispatch session or dispatch job;
- set `refund_status` to `PENDING` and emit `REFUND_REQUIRED`, so the worker refunds it (Section 9.11);
- leave payment status as `SUCCEEDED` until a confirmed refund result changes it to `REFUNDED`.

The payment webhook and cancellation transaction both lock the order row first. This serialization ensures that whichever commits first, the final outcome is consistent:

- if payment success commits first, the later cancellation sees a successful payment and emits refund-required work;
- if cancellation commits first, the later payment success sees a cancelled order and emits refund-required work.

### 9.9 Failed payments

Failed payments are not recorded. The payment stays `PENDING`, the customer can try again, and the order is cancelled
after the payment timeout.

### 9.10 Razorpay

Used when `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` are set. Only test keys are accepted, so no real money moves.

**Who collects.** Each payment records its provider when the order is created, and only that provider can settle it. An unpaid order older than the Razorpay keys moves to Razorpay when its checkout starts. Evaluation accounts, and bills under ₹1, always use the mock provider. The mock webhook's secret is public, so it must never settle a Razorpay payment.

**Starting.** The server creates one Razorpay order for the exact total and keeps its ID in `provider_order_id`. Tabs that start at the same time get the same one, and Razorpay lets it be paid only once. If a Razorpay order exists already, the server first asks whether it was paid, so nobody pays twice.

**Learning of a payment.** Any of these may be missing, late, or repeated; all end in the same step, which locks the order, compares amount and currency, and applies a payment once:

| Source | Trust |
|---|---|
| The browser, through `/api/payments/razorpay/confirm` | HMAC-SHA256 of `order_id\|payment_id` with the key secret, using the order ID kept on the server; then Razorpay is asked for the payment itself |
| Razorpay, through `/api/payments/razorpay/webhook` | HMAC-SHA256 of the raw body with the webhook secret. The hash of the signed body identifies the event, because the event ID header is not signed |
| The worker, every 20 seconds | Asks Razorpay about payments that are still open, first after a minute and then less and less often, for four days |

An `authorized` payment is captured, unless the order was cancelled; Razorpay returns uncaptured money itself.

### 9.11 Refunds

Cancelling a paid order, or a payment arriving for a cancelled one, sets `refund_status = PENDING` in the same transaction. The worker then refunds the full amount:

- Every try sends the same idempotency key, `<payment id>-<retries>`, until Razorpay gives a final answer. A crash or a lost reply can therefore not refund twice.
- No answer: it is tried again after a minute, then less often, at most six hours apart.
- `processed`: payment and order become `REFUNDED`, with a `PAYMENT_REFUNDED` order event.
- `pending`: the refund's ID is kept, and its webhook or the worker finishes it.
- Refused: `refund_status = FAILED`, with Razorpay's reason. The staff's **Refunds** page lists these first, and Operations can try again, which uses a new key. If staff already refunded it on Razorpay's dashboard, it is recorded as refunded.
- A mock payment is marked refunded at once, because no money was taken.

Only full refunds of cancelled orders exist. Partial refunds, and refunds of delivered orders, are not built.

## 10. Transactional event publication

### 10.1 Outbox principle

Every important lifecycle change and its publication intent must be written in the same PostgreSQL transaction. The outbox publisher later sends those events to Redis/Celery.

This prevents the dual-write failure where a database update commits but queue publication is lost.

### 10.2 Event catalogue

| Event type | Produced when | Consumer |
|---|---|---|
| `ORDER_CREATED` | Order and payment commit | None yet |
| `PAYMENT_SUCCEEDED` | Verified payment success commits | None yet |
| `ORDER_ACCEPTED` | Restaurant acceptance commits | Live tracking |
| `ORDER_READY` | Restaurant marks order ready | Dispatch worker, live tracking |
| `RIDER_ASSIGNED` | A rider accepts an offer | Live tracking |
| `DISPATCH_RETRY` | An offer closes without a rider, or a search is due again | Dispatch worker |
| `ORDER_PICKED_UP` | The food is handed over | Live tracking |
| `ORDER_DELIVERED` | Assigned rider completes delivery | Live tracking |
| `ORDER_CANCELLED` | Cancellation commits | Live tracking |
| `REFUND_REQUIRED` | A paid order is cancelled or a late success arrives | Refund worker |

Event payloads must be versioned and contain identifiers and minimal data, not passwords, JWTs, webhook secrets, or unnecessary personal information.

### 10.3 Idempotent consumers

Outbox publishing and queue delivery are at least once. A consumer can receive the same event more than once. Consumers must either:

- deduplicate using the outbox event ID; or
- inspect authoritative aggregate state and perform an idempotent conditional operation.

The dispatch worker must not create a second dispatch session or a second active offer merely because `ORDER_READY` is delivered twice.

## 11. API behaviour and error mapping

`06-api-contracts.md` has the exact schemas. This section defines lifecycle semantics and error codes.

| Condition | Error code | HTTP status |
|---|---|---:|
| Missing/invalid JWT | `UNAUTHORIZED` | 401 |
| Valid user lacks role or resource access | `FORBIDDEN` | 403 |
| Invalid request body/header | `VALIDATION_ERROR` | 422 |
| Missing `Idempotency-Key` | `IDEMPOTENCY_KEY_REQUIRED` | 400 |
| Order does not exist | `ORDER_NOT_FOUND` | 404 |
| Requested transition is not legal | `INVALID_STATE_TRANSITION` | 409 |
| Payment has not succeeded before restaurant acceptance | `PAYMENT_REQUIRED` | 409 |
| Same idempotency key used with changed payload | `IDEMPOTENCY_CONFLICT` | 409 |
| Invalid webhook signature | `INVALID_WEBHOOK_SIGNATURE` | 401 |
| Webhook timestamp outside tolerance | `WEBHOOK_TIMESTAMP_INVALID` | 401 |
| Webhook event ID reused with changed payload | `WEBHOOK_EVENT_CONFLICT` | 409 |
| Webhook amount does not match expected amount | `PAYMENT_AMOUNT_MISMATCH` | 422 |
| Payment already has a successful outcome | None; recorded as ignored | 200 |
| Actor is not the assigned rider | `FORBIDDEN` | 403 |

All errors use the standard envelope defined by the API document, for example:

```json
{
  "error": {
    "code": "PAYMENT_REQUIRED",
    "message": "The order cannot be accepted until payment succeeds",
    "details": {
      "payment_status": "PENDING"
    },
    "request_id": "<request-id>"
  }
}
```

Do not expose stack traces, raw SQL errors, payment secrets, or full signature material in client-facing error details.

## 12. Concurrency and correctness invariants

The following invariants must hold regardless of request timing, duplicate messages, or worker restarts.

| ID | Invariant | Enforcement |
|---|---|---|
| OI-01 | An order is created at most once for a customer/idempotency-key pair | Unique composite key and transactional insert |
| OI-02 | Same key with changed request content is rejected | Stored request hash comparison |
| OI-03 | Order transitions follow the defined state machine | Order row lock and transition validation |
| OI-04 | Restaurant acceptance requires payment success | Transactional check of `payment_status` |
| OI-05 | Payment webhook never directly accepts an order | Separate state ownership and service boundary |
| OI-06 | A cancelled order is never resurrected by late payment success | Order lock and terminal-state guard |
| OI-07 | Payment webhook event is processed once as a business operation | Unique event ID and atomic event/payment transaction |
| OI-08 | Same event ID with changed body is not accepted as a duplicate | Stored raw-body hash comparison |
| OI-09 | One order cannot have two active rider assignments | Assignment transaction and partial unique index |
| OI-10 | Rider capacity is released only once | Conditional assignment terminal transition and same-transaction counter decrement |
| OI-11 | Delivery completion and capacity release are atomic | Order/assignment/rider transaction |
| OI-12 | A critical state change cannot commit without its outbox intent | Transactional outbox insert |

### 12.1 Required lock ordering

For transactions touching lifecycle data, use the lock order defined by `02-database-design.md`:

1. `orders` row;
2. `payments` row, when relevant;
3. `dispatch_sessions` row, when relevant;
4. `dispatch_offers` row, when relevant;
5. `rider_assignments` row, when relevant;
6. `riders` row;
7. append event/outbox rows.

Payment webhook processing locks the order before the payment attempt. Avoid acquiring a payment/order lock in reverse order in another path.

### 12.2 Use database time for correctness

Use PostgreSQL time for:

- accepted/ready/pickup/delivery/cancellation timestamps;
- webhook event processing timestamps;
- any payment validity or expiry rules;
- order/assignment transaction decisions.

Client-device time must not be trusted to decide whether a transition is valid.

### 12.3 Retry rules

- Retry transient database/network failures only when the operation is idempotent or its transaction definitely rolled back.
- Retry deadlock/serialization failures by rerunning the entire transaction a small, bounded number of times.
- Do not retry permanent validation, ownership, invalid-state, or signature failures.
- Queue retries must not bypass database invariants.

## 13. Order timeline and audit requirements

`order_events` is the append-only internal history of each order.

It records:

- `ORDER_CREATED`;
- `STATUS_CHANGED`: each other order status transition, including previous and new status;
- `PAYMENT_SUCCEEDED` and `PAYMENT_REFUNDED`;
- `ORDER_CANCELLED` with actor and safe reason metadata;
- `RIDER_ASSIGNED`.

Every event should include:

- order ID;
- event type;
- occurrence timestamp;
- actor type (`CUSTOMER`, `RESTAURANT`, `RIDER`, `ADMIN`, `SYSTEM`, or `PAYMENT_PROVIDER`);
- actor user ID where there is a user actor;
- bounded metadata sufficient to explain the event.

Events are append-only during normal operation. Do not rewrite historical status transitions to make the current state appear different. Corrections should be represented as new audit/operations events.

## 14. Read model and API retrieval semantics

### 14.1 `GET /api/orders/{id}`

The endpoint returns the current authoritative order state and required fields:

- `id`;
- `status`;
- `total`.

It may additionally include restaurant, item, payment, assignment, and lifecycle timestamp details according to the caller's authorization.

Authorization is resource-based:

- customer can retrieve only their own orders;
- restaurant can retrieve orders belonging to its restaurant;
- assigned rider can retrieve the operational details needed for its assigned order;
- admin access is explicitly authorized and audited.

### 14.2 Stale read behaviour

PostgreSQL is authoritative for order/payment state. Do not serve a possibly stale Redis copy as the final answer for an order status or payment status. Read current order status from PostgreSQL or from a transactionally maintained read model with a clearly defined consistency guarantee.

### 14.3 Customer-visible timeline

Customers follow progress through the timestamps on the order. `order_events` is not exposed.

## 15. Tests

`tests/integration` covers this document against real PostgreSQL and Redis, and CI runs it on every push:

| File | Covers |
|---|---|
| `test_orders.py`, `test_ordering.py` | Creation, idempotency, options, pricing, and coupons |
| `test_transitions.py` | Every legal and illegal status change |
| `test_payments.py`, `test_razorpay.py` | Webhooks, late payments, and refunds |
| `test_waiting.py` | Preparation times and timeouts |
| `test_handover.py` | Pickup and delivery codes |

## 16. Operational logging and metrics

Use structured logs with stable event names and safe identifiers. Do not log secrets, password hashes, JWTs, full payment signatures, or unnecessary full webhook payloads.

Log events for orders and payments:

- `orders.timed_out`;
- `payments.amount_mismatch`, `payments.check_failed`, `payments.confirmation_delayed`, `payments.unavailable`;
- `payments.refund_delayed`, `operations.refund_failed`;
- `security.webhook_event_conflict`, `security.payment_signature_invalid`.

There are no order or payment metrics; the HTTP metrics by route and status cover these endpoints.

Metric labels must remain low-cardinality. Do not use order IDs, user IDs, event IDs, or payment IDs as metric labels.

## 17. Security and privacy considerations

- All order endpoints require JWT authentication except the two payment webhooks, which use HMAC signatures.
- The authenticated principal, not a client-supplied ID alone, determines ownership.
- Restaurant users can act only on orders for their restaurant.
- Riders can change pickup/delivery status only for their active assigned orders.
- Customers can access only their own orders and associated tracking information.
- Admin operations require explicit role checks. Changes to orders are recorded in `order_events`; other staff actions in the audit log.
- Webhook signature verification uses the raw bytes and constant-time comparison.
- Enforce a maximum webhook body size before parsing.
- Reject malformed and oversized input.
- Keep the webhook secret in environment/secret configuration; do not commit it except the documented evaluation value in an evaluation environment.
- Store a hash of the raw webhook body for audit/deduplication, not the full body unless a justified retention requirement exists.
- Redact sensitive fields from logs and error responses.

## 18. Decisions

### 18.1 Decisions adopted in v1

| Topic | Decision |
|---|---|
| Initial order status | `PLACED` |
| Initial payment status | `PENDING` |
| Acceptance prerequisite | Payment status must be `SUCCEEDED` |
| Payment webhook ownership | Payment module updates payment state only; it does not accept the order |
| Order lifecycle | `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`, with eligible pre-pickup cancellation |
| Terminal order states | `DELIVERED`, `CANCELLED` |
| Duplicate status request | Same current target is an idempotent no-op |
| Cancellation policy | Customer may cancel `PLACED`; restaurant/admin may cancel `PLACED`, `ACCEPTED`, or `READY`; the system cancels orders that wait too long; no ordinary cancellation after pickup |
| Payment webhook event dedupe | Provider event ID + exact raw-body hash |
| Signature timestamp tolerance | 300 seconds by default, configurable |
| Webhook amount convention | INR major units converted exactly to paise |
| Late payment success after cancellation | Record captured payment; keep order cancelled; refund it |
| Refund scope | Full refunds of cancelled orders, by the worker; not marked refunded without confirmation |
| Payment initiation | Initial payment attempt created with order; Razorpay in test mode if its keys are set, otherwise a mock provider |

**End of document — TML-LIFE-003**
