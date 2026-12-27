# Tomato Live — API Contracts & OpenAPI Specification

| Field | Value |
|---|---|
| Document ID | TML-API-006 |
| Version | 1.2 |
| Status | Implemented; where they differ, the code decides |
| Date | 21 December 2026 |
| Scope | HTTP API, SSE contract, authentication, validation, response and error schemas |
| Related documents | `01-system-architecture.md`, `02-database-design.md`, `03-order-and-payment-lifecycle.md`, `04-dispatch-engine-and-concurrency.md`, `05-location-and-tracking.md`, `07-deployment-testing-and-operations.md` |

---

## 1. Purpose

This document defines the externally visible API contract for Tomato Live. It consolidates the required endpoints from the assignment brief and makes their authentication, authorization, request schemas, response schemas, status codes, validation rules, and failure behaviour explicit.

The contract is designed for two audiences:

1. **API clients:** customer, restaurant, rider, admin, and payment-provider integrations.
2. **Automated evaluation:** test harnesses that call the exact paths and inspect the exact response fields specified in the problem statement.

The paths and test-hook shapes explicitly marked **fixed evaluation contract** must not be renamed or incompatibly changed.

This document describes the API boundary. Business rules and transaction internals remain owned by Documents 02–05. The generated FastAPI OpenAPI document at `/openapi.json` and Swagger UI at `/docs` must be kept consistent with this specification.

## 2. Contract principles

1. Preserve all exact paths and required fields from the assignment.
2. Use JSON for ordinary request and response bodies, except the SSE stream.
3. Use UUID strings for internal entity identifiers in the initial implementation.
4. Require JWT authentication for user-facing endpoints, except the payment-provider webhook and explicitly enabled evaluation actor-creation hook.
5. Enforce both role authorization and resource ownership; a valid JWT alone does not grant access to every resource.
6. Validate all input at the API boundary and repeat correctness-critical checks in the service/database transaction.
7. Use a single error envelope across all JSON endpoints.
8. Represent money in API responses as a decimal major-unit value, while PostgreSQL stores integer minor units.
9. Use UTC timestamps in RFC 3339 / ISO 8601 format with an explicit timezone offset, normally `Z`.
10. Never expose passwords, password hashes, JWT signing keys, webhook secrets, raw webhook signatures, or internal stack traces.
11. Do not change a successful response into a different business outcome on client retry; use idempotency where defined.
12. Do not expose internal ORM models directly as API schemas.

## 3. Base URL, content types, and conventions

### 3.1 Base path

All application APIs use the `/api` prefix. There is no additional version segment in v1 because the assignment supplies fixed paths.

Examples:

```text
POST /api/orders
GET  /api/orders/{order_id}
GET  /api/orders/{order_id}/track
```

The route placeholder notation `{order_id}` is FastAPI syntax for the same path segment shown as `:id` in the problem statement. The externally visible URL remains `/api/orders/<id>`.

### 3.2 Content types

| Request / response | Content type |
|---|---|
| Standard JSON request | `application/json` |
| Standard JSON response | `application/json` |
| Payment webhook request | `application/json` |
| SSE tracking response | `text/event-stream` |

The payment webhook signature is calculated over the exact raw request bytes. JSON parsing and validation must happen only after signature verification.

### 3.3 Identifier format

Internal IDs are UUIDs serialized as canonical strings. Examples in this document use readable labels such as `order_101` where they make a flow easier to read; real API examples and evaluation responses should use the IDs returned by the service. Clients must treat IDs as opaque strings and must not parse business meaning from them.

### 3.4 Timestamp format

All timestamps returned by the API use UTC RFC 3339 format, for example:

```text
2026-12-21T14:48:05Z
```

Timestamp inputs must include an explicit timezone. The client device clock is never authoritative for offer expiry or rider freshness.

### 3.5 Money format

- Database storage: integer minor units (`BIGINT`).
- Initial currency: `INR`.
- API `total`: decimal major-unit value, e.g. `500.00` means ₹500.00.
- Server calculates totals from authoritative menu prices.
- Clients must not submit an authoritative `total` value.
- Internal arithmetic must use integer minor units or exact decimal types, never binary floating-point arithmetic.

The required JSON field is named `total`. The generated schema should describe it as a JSON number with two decimal places for INR. Avoid serializing it as an integer number of paise.

---

## 4. Authentication and authorization

### 4.1 JWT transport

Authenticated endpoints require:

```http
Authorization: Bearer <access_token>
```

The JWT is signed by the application using a configured secret or private key. Tokens must include at least:

```json
{
  "sub": "<user-uuid>",
  "role": "CUSTOMER",
  "iat": 1790000000,
  "exp": 1790003600
}
```

The example timestamps are illustrative. The API must not accept tokens based only on their decoded payload; signature, expiry, issuer/audience if configured, and active-account status must be verified.

Allowed roles:

- `CUSTOMER`
- `RESTAURANT`
- `RIDER`
- `ADMIN`

Role values are uppercase in JWT claims and API representations.

### 4.2 Authorization matrix

| Endpoint / operation | CUSTOMER | RESTAURANT | RIDER | ADMIN | Unauthenticated provider |
|---|---:|---:|---:|---:|---:|
| Create order | Own identity | No | No | No, unless explicit admin workflow added | No |
| Read order | Own orders | Orders belonging to own restaurant | Orders assigned to rider | Yes | No |
| `PLACED → ACCEPTED` | No | Own restaurant only | No | Yes, audited override only | No |
| `ACCEPTED → READY` | No | Own restaurant only | No | Yes, audited override only | No |
| `READY → PICKED_UP` | No | No | Assigned rider only | Yes, audited override only | No |
| `PICKED_UP → DELIVERED` | No | No | Assigned rider only | Yes, audited override only | No |
| Cancel eligible pre-pickup order | Own order, subject to policy | Own restaurant, subject to policy | No | Yes | No |
| Rider location ping | No | No | Matching rider only | No, unless explicit support workflow added | No |
| List rider offers | No | No | Matching rider only | Read-only support access may be added | No |
| Accept rider offer | No | No | Matching rider only | No, unless explicit audited override added | No |
| Track order | Own order | Own restaurant's order | Assigned rider's order | Yes | No |
| AI support | Own order | Own restaurant's order / ops scope | Assigned order / ops scope | Yes | No |
| Payment webhook | No | No | No | No | Yes, valid HMAC only |
| Create evaluation actors | No | No | No | No | No; evaluation flag and deployment access required |

An admin override must be a deliberate, audited service operation. It must not be implemented by weakening the ordinary customer, restaurant, or rider checks.

### 4.3 Resource ownership checks

The service must resolve the authenticated subject to the corresponding resource before returning data or changing state.

Examples:

- A customer can read an order only when `orders.customer_id` matches the authenticated customer identity.
- A restaurant can change order status only when the order's `restaurant_id` belongs to that restaurant identity.
- A rider can submit a location only when the authenticated rider profile ID equals the `{rider_id}` path parameter.
- A rider can list or accept offers only for their own rider profile.
- A rider can mark an order `PICKED_UP` or `DELIVERED` only when the rider has the active assignment for that order.

Return `403 FORBIDDEN` for an authenticated principal that lacks permission. Return `404 NOT_FOUND` where resource-existence hiding is part of the chosen authorization policy. Apply the policy consistently; do not leak another customer's order details in an error message.

### 4.4 Authentication endpoints (supporting API)

The assignment does not prescribe sign-in paths. Customers, restaurants, riders, and staff each have their own; [Document 11](11-accounts-and-roles.md) explains the design and `/docs` has every field. `{portal}` is `restaurant` or `rider`, and for passwords also `staff`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/auth/customer/code`, `/customer/verify` | Email a code; exchange it for a session, creating the account the first time |
| `GET` | `/api/auth/options` | Whether Google sign-in is switched on |
| `GET` | `/api/auth/google/start`, `/google/callback` | Pages, not API calls: to Google and back, for customers, restaurants, and riders |
| `POST` | `/api/auth/{portal}/register`, `/{portal}/confirm` | Open a partner account; it exists once the emailed code comes back |
| `POST` | `/api/auth/{portal}/login` | Restaurants and riders: email and password |
| `POST` | `/api/auth/staff/login`, `/staff/two-step` | Staff: password, then a code from the authenticator app |
| `POST` | `/api/auth/{portal}/forgot-password`, `/{portal}/reset-password` | New password by emailed code; signs out every device |
| `POST` | `/api/auth/refresh`, `/logout` | Use or end the session in the refresh cookie |
| `GET`, `PATCH` | `/api/auth/me` | Own account, profile IDs, and approval status |
| `GET`, `DELETE`, `POST` | `/api/auth/sessions`, `/{id}`, `/close-others` | See and sign out devices |
| `POST` | `/api/auth/change-password` | Everyone with a password |
| `GET`, `POST`, `PUT`, `DELETE` | `/api/customer/addresses`, `/{id}` | Saved addresses |
| `GET`, `PUT` | `/api/restaurant/application`, `/api/rider/application` | Apply, or correct an application |
| `GET`, `POST` | `/api/staff/...` | Applications, customers, team, and audit log, by staff level |
| `GET` | `/api/restaurants` | Public. Approved restaurants with something on sale; filter by `lat` and `lng`, `q`, `cuisine`, `open_only`, and `pure_veg`; `sort` by `nearest`, `price`, or `name`; paged |
| `GET` | `/api/restaurants/{id}`, `/{id}/menu`, `/api/photos/{id}` | Public. One restaurant, its dishes, a photo |
| `PUT` | `/api/restaurants/{id}/menu/{item_id}/options` | A dish's sizes and add-ons; the restaurant itself only. In a group with `sets_price`, the chosen option's price replaces the dish's; in others it is added |
| `POST` | `/api/orders/quote` | Customer. The bill for a basket, by the same steps as ordering; saves nothing |
| `GET` | `/api/coupons` | Customer. Coupons they can use now |
| `GET`, `POST`, `PATCH` | `/api/staff/coupons`, `/{id}` | Every level can look; creating and stopping need Operations |
| `PATCH`, `PUT` | `/api/restaurants/{id}`, `/{id}/photo` | Description, cuisines, hours, pausing, and photo; the restaurant itself only |
| `POST`, `PATCH`, `DELETE`, `PUT` | `/api/restaurants/{id}/menu`, `.../menu/{item_id}`, `.../photo` | Add, change, or remove a dish, or set its photo; the restaurant itself only |
| `GET` | `/api/orders` | The caller's own orders; staff see all; paged |

**Paging.** Lists take `limit` (1 to 100) and answer with `has_more`. Orders continue with `after`, the ID of the last order received, so new orders do not shift the pages. Restaurants and the staff's applications, customers, coupons, and audit log continue with `offset`; applications answer with `total` in place of `has_more`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/payments/checkout` | Customer. Returns `paid`, or what Razorpay's window needs. Without Razorpay keys a mock provider approves at once, and the path is absent when `APP_ENV=production` |
| `POST` | `/api/payments/razorpay/confirm` | Customer. Razorpay's signed result from the browser; `400 INVALID_PAYMENT_SIGNATURE` if it does not verify |
| `POST` | `/api/payments/razorpay/webhook` | Razorpay's events, authenticated by `X-Razorpay-Signature` |
| `GET` | `/api/riders/{id}/dashboard` | Offers with details, and current orders |
| `PATCH` | `/api/riders/{id}` | Start or stop receiving offers |
| `GET` | `/api/places?q=&lat=&lng=` | Up to six addresses, nearby ones first. No sign-in; `503 PLACES_UNAVAILABLE` if the search server is off or down |
| `GET` | `/api/places/at?lat=&lng=` | The street and area at a point, or an empty list |
| `GET` | `/api/orders/{id}/route` | What is left of the journey: from the rider to the restaurant and the customer, with the turns. Not for restaurants |
| `GET` | `/api/restaurants/{id}/arrivals` | When the riders collecting its `READY` orders arrive; the restaurant itself only |
| `GET` | `/api/operations/overview` | Counts, online riders, active orders; staff only |
| `GET`, `POST` | `/api/operations/refunds`, `/{id}/retry` | Every level can look; retrying a refused refund needs Operations |

Every successful sign-in returns this, and sets the refresh token in an `HttpOnly` cookie:

```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_in": 900,
  "user": {
    "id": "<user-uuid>",
    "role": "CUSTOMER"
  }
}
```

Never return a password hash. These are supporting endpoints, not fixed evaluator hooks.

---

## 5. Common request validation

### 5.1 JSON validation

Reject malformed JSON, missing required fields, unexpected types, invalid enum values, non-finite numbers, and values outside documented limits.

The implementation should use Pydantic request models with strict numeric handling where necessary. Do not silently coerce arbitrary strings into numbers for coordinates, quantities, or money.

### 5.2 Unknown fields

Request models ignore unknown fields. This keeps the API usable by clients that send extra data; protected values are never read from the request. In particular, a client-supplied `total`, `payment_status`, `assigned_rider_id`, `active_order_count`, or internal `status` override must never be trusted during order creation.

### 5.3 Validation limits

Initial limits (configuration may tighten them, but must not loosen correctness bounds):

| Input | Rule |
|---|---|
| `Idempotency-Key` | Required for order creation; 1–128 visible ASCII characters |
| Order `items` | 1–50 entries |
| Item `quantity` | Integer 1–20 per line |
| `customer_note` | Optional; maximum 500 characters |
| Address text | Required non-empty string; maximum 500 characters |
| Latitude | Finite number from -90 through 90 |
| Longitude | Finite number from -180 through 180 |
| GPS accuracy | Optional finite positive number within configured limit |
| Offer ID / order ID / rider ID | Valid internal identifier format |
| Support question | 1–2,000 characters |
| Support tool-call budget | Bounded per request by server configuration |

These are initial product/API limits rather than evaluator-specified exact values. Keep them centralized in schemas/configuration and document any changes.

### 5.4 Input normalization

- Normalize email addresses before uniqueness checks.
- Normalize idempotency request payloads before hashing.
- Strip leading/trailing whitespace from identifiers and human-readable strings where appropriate.
- Do not normalize or rewrite the raw payment webhook body before HMAC verification.
- Do not round a supplied GPS coordinate before validation; storage precision policy belongs to the location module.

---

## 6. Standard response conventions

### 6.1 Success responses

Use normal HTTP status codes and return a JSON object. A successful mutation response should identify the resource and its resulting state where appropriate.

### 6.2 Error envelope

All JSON API errors use this envelope:

```json
{
  "error": {
    "code": "INVALID_STATE_TRANSITION",
    "message": "Order cannot move from PLACED to READY",
    "details": {
      "current_status": "PLACED",
      "requested_status": "READY"
    },
    "request_id": "<request-id>"
  }
}
```

Rules:

- `error.code`: stable machine-readable code.
- `error.message`: safe human-readable explanation.
- `error.details`: optional structured validation/business details; must not expose secrets or private data.
- `error.request_id`: request correlation identifier when available.

Validation errors may include an array of field-specific details:

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed",
    "details": {
      "fields": [
        {
          "field": "items.0.quantity",
          "issue": "must be at least 1"
        }
      ]
    },
    "request_id": "<request-id>"
  }
}
```

FastAPI's default `detail` response must be replaced or normalized by a global exception handler so the API has one consistent error format.

### 6.3 Common HTTP status codes

| HTTP status | Use |
|---:|---|
| `200 OK` | Successful read or successful action that returns a result |
| `201 Created` | New resource created synchronously |
| `202 Accepted` | Request durably accepted for asynchronous processing |
| `204 No Content` | Successful operation with no response body, only where explicitly defined |
| `400 Bad Request` | Malformed request/header syntax |
| `401 Unauthorized` | Missing, invalid, expired, or unverifiable authentication; invalid webhook signature |
| `403 Forbidden` | Authenticated actor lacks permission |
| `404 Not Found` | Resource does not exist or is deliberately hidden from caller |
| `409 Conflict` | Idempotency conflict, illegal transition, expired offer, capacity conflict, or state race |
| `422 Unprocessable Entity` | Syntactically valid request with schema/semantic validation failure |
| `429 Too Many Requests` | Rate limit exceeded |
| `500 Internal Server Error` | Unexpected internal failure; no stack trace in response |
| `503 Service Unavailable` | Required dependency is unavailable or the operation cannot safely proceed |

### 6.4 Error-code catalogue

| Code | Typical HTTP status | Meaning |
|---|---:|---|
| `VALIDATION_ERROR` | 422 | Request fields failed validation |
| `UNAUTHORIZED` | 401 | Authentication is absent or invalid |
| `FORBIDDEN` | 403 | Actor lacks permission |
| `NOT_FOUND` | 404 | Resource was not found or is hidden |
| `ORDER_NOT_FOUND` | 404 | Requested order unavailable |
| `RIDER_NOT_FOUND` | 404 | Requested rider unavailable |
| `OFFER_NOT_FOUND` | 404 | Offer unavailable to this caller |
| `IDEMPOTENCY_KEY_REQUIRED` | 400 | Order creation omitted Idempotency-Key |
| `IDEMPOTENCY_CONFLICT` | 409 | Same idempotency key used with a different request hash |
| `INVALID_STATE_TRANSITION` | 409 | Requested order transition is illegal |
| `EMAIL_ALREADY_REGISTERED` | 409 | Registration used an email that already has an account |
| `PAYLOAD_TOO_LARGE` | 413 | Webhook body exceeds 64 KB |
| `PAYMENT_REQUIRED` | 409 | Restaurant attempted acceptance before successful payment |
| `PAYMENT_AMOUNT_MISMATCH` | 422 | Webhook amount does not match expected amount |
| `INVALID_WEBHOOK_SIGNATURE` | 401 | HMAC signature is invalid |
| `WEBHOOK_TIMESTAMP_INVALID` | 401 | Webhook timestamp is outside configured tolerance or malformed |
| `OFFER_EXPIRED` | 409 | Offer acceptance was attempted after expiry |
| `OFFER_NOT_AVAILABLE` | 409 | Offer is not pending or has another terminal outcome |
| `RIDER_CAPACITY_REACHED` | 409 | Rider has no remaining capacity at acceptance time |
| `ORDER_ALREADY_ASSIGNED` | 409 | Order already has an active assignment |
| `WEBHOOK_EVENT_CONFLICT` | 409 | Webhook event ID reused with a different payload |
| `RIDER_UNAVAILABLE` | 409 | Rider is not eligible to accept this offer |
| `LOCATION_UNAVAILABLE` | 503 | Location service cannot safely process the ping/search |
| `RATE_LIMITED` | 429 | Caller exceeded a configured limit |
| `DEPENDENCY_UNAVAILABLE` | 503 | Required database, Redis, or upstream dependency is unavailable |
| `AI_SUPPORT_UNAVAILABLE` | 503 | Order data needed for the answer cannot be read; a model outage alone uses the template fallback |

---

## 7. Endpoint catalogue

### 7.1 Fixed assignment endpoints

The following paths and methods are mandatory and must remain unchanged:

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/orders` | Create an order with idempotency protection |
| `POST` | `/api/orders/{order_id}/status` | Request a legal order status transition |
| `GET` | `/api/orders/{order_id}` | Read an order |
| `GET` | `/api/orders/{order_id}/track` | Stream order tracking over SSE |
| `POST` | `/api/riders/{rider_id}/location` | Ingest a rider location ping |
| `GET` | `/api/riders/{rider_id}/offers` | List the authenticated rider's pending offers |
| `POST` | `/api/riders/{rider_id}/offers/{offer_id}/accept` | Accept a dispatch offer |
| `POST` | `/api/payments/webhook` | Receive and verify a signed payment event |
| `POST` | `/api/support/ask` | Ask an evidence-grounded support question |
| `GET` | `/api/restaurants/{restaurant_id}/menu` | List orderable items (supporting endpoint; see Section 7.3) |

### 7.2 Fixed evaluation hooks

These contracts are especially strict because the automated evaluator uses them:

1. `POST /api/eval/actors` with the exact request and response field names defined in Section 15; enabled by an environment flag.
2. `GET /api/riders/{rider_id}/offers` with response shape `{"offers":[{"offer_id":"...","order_id":"..."}]}`.
3. `POST /api/payments/webhook` with exact signature header format and configured test secret.
4. Order JSON includes at least `id`, `status`, and `total`.

Do not require additional request fields on the fixed minimal examples. Optional enhancements may be accepted, but the mandatory fields and paths must keep working.

### 7.3 Restaurant menu (supporting endpoint)

```http
GET /api/restaurants/{restaurant_id}/menu
```

Returns the available items, which is how a client obtains `menu_item_id`:

```json
{
  "restaurant_id": "<restaurant-uuid>",
  "items": [
    {"id": "<menu-item-uuid>", "name": "Margherita Pizza", "price": 250.00, "currency": "INR"}
  ]
}
```

Unknown or inactive restaurants return `404 NOT_FOUND`. Restaurants created by `/api/eval/actors` get a default menu.

---

## 8. Create order

### 8.1 Contract

```http
POST /api/orders
Authorization: Bearer <customer-jwt>
Idempotency-Key: <client-generated-key>
Content-Type: application/json
```

**Role:** `CUSTOMER` only.

**Purpose:** Create an order in `PLACED` state and create its initial `PENDING` payment attempt. This endpoint does not mean payment has succeeded and does not mean the restaurant has accepted the order.

### 8.2 Request schema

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
    "address": "12 Example Road, Hyderabad",
    "lat": 17.3900,
    "lng": 78.4900
  },
  "customer_note": "Please call on arrival"
}
```

| Field | Type | Required | Rules |
|---|---|---:|---|
| `restaurant_id` | UUID string | Yes | Must identify an active restaurant |
| `items` | Array | Yes | 1–50 entries |
| `items[].menu_item_id` | UUID string | Yes | Item must exist, be available, and belong to the selected restaurant |
| `items[].quantity` | Integer | Yes | 1–20 |
| `delivery_address` | Object | Yes | Immutable order-time delivery snapshot |
| `delivery_address.address` | String | Yes | Non-empty, maximum 500 characters |
| `delivery_address.lat` | Number | Yes | Finite value in [-90, 90] |
| `delivery_address.lng` | Number | Yes | Finite value in [-180, 180] |
| `customer_note` | String | No | Maximum 500 characters |

`total`, `total_minor`, `status`, `payment_status`, `customer_id`, and `assigned_rider_id` are not accepted as client inputs. They are ignored if sent and never used to set database state.

#### Simplified requests in evaluation deployments

The brief fixes this endpoint's path and header but not its body, and `/api/eval/actors` returns only restaurant IDs. So that a caller knowing only a `restaurant_id` can order, deployments with `ENABLE_EVAL_ENDPOINTS=true` also accept:

| Omitted or different | Treated as |
|---|---|
| `items` absent | One unit of the restaurant's default menu item, which is its cheapest available one |
| Item without `menu_item_id` (for example `{"name", "quantity", "price"}`) | The default menu item at the given quantity; the client's price is ignored |
| `qty` instead of `quantity` in an item | Read as `quantity` |
| `delivery_address` as plain text, or with an `address` but no position | The text is kept, at a point about 1 km from the restaurant |
| `delivery_address` absent | A fixed point about 1 km from the restaurant |
| `delivery_address` given as `{lat, lng}` without `address` | Accepted with a placeholder address |

An explicitly empty `items` list, a non-positive quantity, an unknown `menu_item_id`, or a missing `restaurant_id` is still rejected. Outside evaluation deployments the full schema above is required.

### 8.3 Processing requirements

1. Authenticate a `CUSTOMER`.
2. Require the `Idempotency-Key` header (1–128 visible ASCII characters).
3. Normalize the validated request and compute a stable request hash.
4. If `(customer_id, key)` already exists with the same hash, return the original stored response.
5. If the key exists with a different hash, return `409 IDEMPOTENCY_CONFLICT`.
6. Verify restaurant and menu-item availability/ownership.
7. Calculate prices on the server in integer minor units.
8. Atomically create the order, item snapshots, idempotency record, initial payment attempt, order event, and required outbox event.
9. Return the persisted result.

The database unique constraint on `(customer_id, idempotency_key)` is the concurrency authority. An application-only pre-check is insufficient.

### 8.4 Success response

**HTTP:** `201 Created` for the first successful creation; a same-key retry returns the stored original success status/body.

```json
{
  "id": "<order-uuid>",
  "status": "PLACED",
  "total": 500.00
}
```

The response must include all three required fields:

- `id`
- `status`
- `total`

Additional non-sensitive fields may be added, but the required fields must not be renamed or removed.

### 8.5 Error responses

| Condition | Status | Code |
|---|---:|---|
| Missing Idempotency-Key | 400 | `IDEMPOTENCY_KEY_REQUIRED` |
| Invalid payload | 422 | `VALIDATION_ERROR` |
| Restaurant/menu item unavailable | 422 | `VALIDATION_ERROR`, naming the field |
| Restaurant closed or paused | 409 | `RESTAURANT_CLOSED` |
| Address beyond `DELIVERY_MAX_DISTANCE_M`, for signed-in customers | 409 | `TOO_FAR` |
| `expected_total` was sent and the order now costs something else | 409 | `PRICE_CHANGED`, with the new `total` in `details` |
| The coupon does not exist, has ended, is used up, or does not fit this basket | 409 | `COUPON_NOT_USABLE` |
| Same key, different payload | 409 | `IDEMPOTENCY_CONFLICT` |
| Caller is not a customer | 403 | `FORBIDDEN` |
| Database unavailable | 503 | `DEPENDENCY_UNAVAILABLE` |

---

## 9. Update order status

### 9.1 Contract

```http
POST /api/orders/{order_id}/status
Authorization: Bearer <access-token>
Content-Type: application/json
```

**Purpose:** Request a single order state transition. The server derives the actor from the JWT; the client cannot supply an arbitrary `actor_id` or role.

### 9.2 Request schema

For ordinary transitions:

```json
{
  "status": "READY"
}
```

Allowed requested values:

- `ACCEPTED`
- `READY`
- `PICKED_UP`
- `DELIVERED`
- `CANCELLED` (only where cancellation policy permits it)

The client may optionally supply a bounded `reason` for cancellation if the implementation enables it:

```json
{
  "status": "CANCELLED",
  "reason": "Restaurant cannot fulfil the order"
}
```

With `ACCEPTED`, an optional `preparation_minutes` (1 to 180) says when the food will be ready; without it, the restaurant's usual time applies. The order then carries `ready_by`. A cancelled order carries `cancelled_by`, which is `SYSTEM` if a step took too long (Document 03, Section 8.8).

Do not allow clients to set internal payment, dispatch-session, assignment, or rider-capacity states through this endpoint.

### 9.3 Actor and transition matrix

| Requested transition | Required actor | Additional checks |
|---|---|---|
| `PLACED → ACCEPTED` | Associated restaurant | Payment state must be `SUCCEEDED` |
| `ACCEPTED → READY` | Associated restaurant | Restaurant owns the order |
| `READY → PICKED_UP` | Assigned rider; the restaurant through 9.7 if the order uses codes | Rider has active assignment; assignment is valid |
| `PICKED_UP → DELIVERED` | Assigned rider | Rider has active assignment and order is picked up; the customer's `code` if the order uses codes |
| Eligible pre-pickup state → `CANCELLED` | Customer / associated restaurant / admin according to Document 03 | Cancellation policy and assignment/offer cleanup enforced |

The order service must check the current state and the actor-specific authorization inside the transaction. Do not trust a state value read earlier by the HTTP dependency.

### 9.4 Success response

**HTTP:** `200 OK`.

The body is the full order representation from Section 10.3, so it always includes `id`, `status`, and `total`.

The status change, order event, and outbox event must commit atomically. For `READY`, the outbox event is consumed asynchronously by the dispatch worker; dispatch itself must not run inside the HTTP request.

### 9.5 Duplicate requests

A repeated request that asks for the already-current status should be handled consistently. Recommended v1 behaviour:

- If the same status is already current and the prior transition is complete, return `200 OK` with the current order representation without creating another event or dispatch job.
- If the requested status is not a legal next transition, return `409 INVALID_STATE_TRANSITION`.
- Do not duplicate capacity increments/decrements, assignments, or outbox events on retries.

### 9.6 Errors

| Condition | Status | Code |
|---|---:|---|
| Order missing or hidden | 404 | `ORDER_NOT_FOUND` |
| Wrong role/resource owner | 403 | `FORBIDDEN` |
| Payment not successful for acceptance | 409 | `PAYMENT_REQUIRED` |
| Illegal transition | 409 | `INVALID_STATE_TRANSITION` |
| Rider is not the assigned rider | 403 | `FORBIDDEN` |
| Admin override with no assigned rider | 409 | `RIDER_UNAVAILABLE` |
| The order uses codes and none was sent | 409 | `CODE_REQUIRED` |
| Wrong code; `details.tries_left` says how many remain | 409 | `WRONG_CODE` |
| Too many wrong codes, for 5 minutes | 409 | `CODE_LOCKED` |
| Dependency unavailable | 503 | `DEPENDENCY_UNAVAILABLE` |

`403` means this role can never make the change, or the order is not the caller's. `409 INVALID_STATE_TRANSITION` means the change is illegal from the current status, including a customer cancelling after acceptance.

### 9.7 Hand over the food

`POST /api/orders/{order_id}/handover` with `{"code": "4821"}`, for the order's restaurant. It moves the order to `PICKED_UP` and returns it. Repeating it is harmless. An order that is not `READY` with a rider, or that has no codes, gets `409 INVALID_STATE_TRANSITION`.

### 9.8 Messages

For the order's customer and its current rider; everyone else gets `403`.

- `GET /api/orders/{order_id}/messages` returns `open`, the other person's `contact` (`name`, `phone`) while open, and the latest 200 `messages`, oldest first.
- `POST` with `{"text": "I'm at the gate"}` (1 to 500 characters) returns `201`. It is `409 CHAT_CLOSED` when no rider has the order, and limited to 20 a minute.

---

## 10. Get order

### 10.1 Contract

```http
GET /api/orders/{order_id}
Authorization: Bearer <access-token>
```

**Purpose:** Return the current authorized order representation.

### 10.2 Authorization

- Customer: only their own order.
- Restaurant: only an order belonging to their restaurant.
- Rider: only an order with a current or historically relevant assignment for that rider, according to the access policy.
- Admin: permitted operational access, audited where appropriate.

### 10.3 Success response

**HTTP:** `200 OK`.

```json
{
  "id": "<order-uuid>",
  "status": "READY",
  "total": 500.00,
  "payment_status": "SUCCEEDED",
  "currency": "INR",
  "restaurant_id": "<restaurant-uuid>",
  "created_at": "2026-12-21T14:30:00Z",
  "updated_at": "2026-12-21T14:48:05Z"
}
```

The following are mandatory and must always be present in an order response:

| Field | Meaning |
|---|---|
| `id` | Order identifier |
| `status` | Current order state |
| `total` | Order total in major currency units |

Other fields are additive. `uses_codes` says whether handovers need codes; `pickup_code` is only ever sent to the assigned rider and `delivery_code` only to the customer (Document 03, Section 7.4). Do not expose the customer's full delivery address to a restaurant or rider unless required for that actor's delivery workflow; apply field-level authorization where necessary.

### 10.4 Errors

- `404 ORDER_NOT_FOUND` when the order does not exist or is hidden.
- `401 UNAUTHORIZED` when no valid token is supplied.
- `403 FORBIDDEN` when the authenticated actor cannot access it.

---

## 11. Rider location ingestion

### 11.1 Contract

```http
POST /api/riders/{rider_id}/location
Authorization: Bearer <rider-jwt>
Content-Type: application/json
```

**Role:** `RIDER`; JWT subject must map to the same rider ID in the path.

### 11.2 Minimum request schema

The evaluator must be able to send this minimal body:

```json
{
  "lat": 17.3850,
  "lng": 78.4867
}
```

Optional metadata may be accepted:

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

| Field | Type | Required | Rules |
|---|---|---:|---|
| `lat` | Number | Yes | Finite, [-85.05, 85.05], the range Redis GEO can index |
| `lng` | Number | Yes | Finite, [-180, 180] |
| `accuracy_m` | Number | No | Positive and finite |
| `heading_deg` | Number | No | Finite, [0, 360) |
| `speed_mps` | Number | No | Non-negative and finite |
| `sequence` | Integer | No | Non-negative; monotonic when client supports it |
| `client_recorded_at` | Timestamp | No | Diagnostic only; not freshness authority |

The backend uses server/Redis time for `received_at` and the 60-second online threshold. It must not trust a client timestamp to keep a rider online.

### 11.3 Processing

1. Verify JWT and rider/path identity.
2. Check the rider is enabled.
3. Validate coordinates and optional metadata.
4. Atomically update Redis GEO, last-seen index, and latest-location metadata.
5. Publish an ephemeral rider-location event after the update succeeds.
6. Return the server-received timestamp.

This endpoint must not synchronously dispatch orders, fan out to every customer connection, or persist every ping to PostgreSQL.

### 11.4 Success response

**HTTP:** `200 OK`.

```json
{
  "rider_id": "<rider-uuid>",
  "accepted": true,
  "received_at": "2026-12-21T14:48:05Z"
}
```

A ping whose `sequence` is not newer than the stored one returns `200` with `accepted: false` and the stored position's `received_at`.

### 11.5 Errors

- `401 UNAUTHORIZED`: missing/invalid token.
- `403 FORBIDDEN`: rider identity does not match path or account disabled.
- `422 VALIDATION_ERROR`: invalid coordinates or metadata.
- `503 LOCATION_UNAVAILABLE`: Redis location update failed; do not acknowledge a ping that was not stored.

---

## 12. List rider offers — fixed evaluation contract

### 12.1 Contract

```http
GET /api/riders/{rider_id}/offers
Authorization: Bearer <rider-jwt>
```

**Role:** `RIDER`; the authenticated rider must match `{rider_id}`.

### 12.2 Exact response shape

**HTTP:** `200 OK`.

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

The evaluator requires the shape:

```json
{"offers":[{"offer_id":"...","order_id":"..."}]}
```

Compatibility rules:

- The top-level key must be exactly `offers`.
- Each offer object must contain `offer_id` and `order_id`.
- Return pending, currently actionable offers only; expired or terminal offers must not be represented as actionable.
- An empty result is `{"offers": []}`.
- Do not require query parameters for the basic endpoint.
- For maximum test compatibility, keep the minimal offer object to the two required keys; expose richer offer metadata only through a separate optional endpoint or a deliberate versioned extension.

The API must not allow a rider to list another rider's offers by changing the path ID.

---

## 13. Accept rider offer

### 13.1 Contract

```http
POST /api/riders/{rider_id}/offers/{offer_id}/accept
Authorization: Bearer <rider-jwt>
Content-Type: application/json
```

The assignment does not require a request body. The v1 contract accepts an empty body. If the framework requires a body schema, define it as optional and do not require any fields.

### 13.2 Preconditions

The acceptance transaction must verify all of the following using authoritative database state:

1. Authenticated rider is the `{rider_id}` rider.
2. Offer exists and belongs to this rider.
3. Offer status is `PENDING`.
4. Database current time is strictly before `expires_at`.
5. Order is still `READY`.
6. Order has no active assignment.
7. Dispatch session is in a state that permits acceptance.
8. Rider is enabled and eligible to accept work.
9. Rider capacity has a free slot after acquiring the rider row lock.
10. The order has not been cancelled or otherwise made ineligible.

The API must not trust Redis candidate data as proof of current capacity. The assignment and capacity changes must be committed in one PostgreSQL transaction as described in Document 04.

### 13.3 Success response

**HTTP:** `200 OK`.

```json
{
  "offer_id": "<offer-uuid>",
  "order_id": "<order-uuid>",
  "status": "ACCEPTED",
  "assignment_id": "<assignment-uuid>"
}
```

On successful commit, the response means this rider owns the active assignment. The `RIDER_ASSIGNED` outbox event is written in the same transaction and published asynchronously.

### 13.4 Race and failure semantics

| Condition | Status | Code |
|---|---:|---|
| Offer expired | 409 | `OFFER_EXPIRED` |
| Offer already accepted/rejected/expired/cancelled | 409 | `OFFER_NOT_AVAILABLE` |
| Offer belongs to another rider | 404 or 403 | `OFFER_NOT_FOUND` / `FORBIDDEN` |
| Order already assigned | 409 | `ORDER_ALREADY_ASSIGNED` |
| Rider has no remaining capacity | 409 | `RIDER_CAPACITY_REACHED` |
| Rider disabled/not eligible | 409 | `RIDER_UNAVAILABLE` |
| Order no longer READY | 409 | `OFFER_NOT_AVAILABLE` or `INVALID_STATE_TRANSITION` |

A timeout/acceptance race has exactly one winner. If expiry changes the offer from `PENDING` first, acceptance fails. If acceptance commits while the database expiry predicate is still true, expiry must subsequently do nothing. A successful response must never be sent before the database transaction commits.

---

## 14. Payment webhook — fixed evaluation contract

### 14.1 Exact endpoint and header

```http
POST /api/payments/webhook
Content-Type: application/json
X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>
```

No JWT is required. The webhook is authenticated by the HMAC signature, timestamp tolerance, and provider/event validation.

Deployment configuration must include the exact test secret from the assignment:

```env
PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test
```

This test value must be provided to the evaluation deployment. Do not use it as a real production payment credential.

### 14.2 Exact required request body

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

Required fields:

| Field | Type | Required | Meaning |
|---|---|---:|---|
| `id` | String | Yes | Provider event ID; unique for deduplication |
| `type` | String | Yes | Must be `payment.succeeded` for the required success flow |
| `data.order_id` | UUID string | Yes | Order being paid |
| `data.amount` | Number / exact decimal input | Yes | Payment amount according to the documented provider unit |

### 14.3 Signature calculation

Given the exact raw request body bytes `raw_body`, timestamp string `t`, and configured secret:

```text
signed_payload = ASCII(t) + b"." + raw_body
expected = HMAC-SHA256(secret, signed_payload)
expected_hex = lowercase_hex(expected)
```

The received `v1` value must be compared with the calculated digest using a constant-time comparison such as `hmac.compare_digest`.

Verification order:

1. Read original raw body bytes.
2. Parse the `X-Signature` header and require `t` and `v1`.
3. Validate `t` as Unix seconds and reject outside the configured tolerance (initial default 300 seconds).
4. Recompute HMAC over the exact bytes.
5. Constant-time compare the signature.
6. Parse JSON only after signature validation.
7. Validate event fields and expected payment amount.
8. Process the event idempotently in a database transaction.

Do not re-serialize JSON before computing HMAC. Different whitespace/key ordering changes the signed bytes.

### 14.4 Amount convention

`data.amount` uses the same unit as the API's `total`: major units, so `500` means ₹500.00 and is converted exactly to `50000` paise before comparison.

The brief does not state the unit, but `total` is the only price a test harness can see, so echoing it must work. Keep conversion isolated in the payment-provider adapter and do not use floating-point arithmetic for conversion or comparison.

### 14.5 Success response and duplicate semantics

**HTTP:** `200 OK` for a newly processed event and for an already-processed duplicate event.

New event:

```json
{
  "received": true,
  "processed": true,
  "duplicate": false
}
```

Duplicate event:

```json
{
  "received": true,
  "processed": false,
  "duplicate": true
}
```

The evaluator may only require a successful 2xx response; these fields provide an explicit diagnostic contract. The payment business operation must occur once even when the provider retries the same event.

### 14.6 Payment processing rules

- `webhook_events.event_id` must be unique.
- Verify the order and payment attempt exist.
- Verify the amount matches the persisted expected amount.
- Record success only if the payment/order lifecycle permits it.
- A duplicate event must not create a second successful payment or repeat downstream side effects.
- A payment-success webhook does not itself set the order to `ACCEPTED`; the restaurant performs that transition.
- If the order was already cancelled, follow Document 03's late-payment/refund policy rather than reopening it automatically.

### 14.7 Webhook errors

| Condition | Status | Code |
|---|---:|---|
| Missing or malformed signature | 401 | `INVALID_WEBHOOK_SIGNATURE` |
| Signature mismatch | 401 | `INVALID_WEBHOOK_SIGNATURE` |
| Timestamp invalid / outside tolerance | 401 | `WEBHOOK_TIMESTAMP_INVALID` |
| Invalid JSON or required fields | 422 | `VALIDATION_ERROR` |
| Unknown order/payment | 404 | `ORDER_NOT_FOUND` |
| Body larger than 64 KB | 413 | `PAYLOAD_TOO_LARGE` |
| Amount mismatch | 422 | `PAYMENT_AMOUNT_MISMATCH` |
| Database unavailable before commit | 503 | `DEPENDENCY_UNAVAILABLE` |

Do not return `200` for a validly signed event that has not been durably recorded, unless the provider contract explicitly defines a safe retryable acknowledgement protocol. A transient database failure should cause a retryable non-2xx response.

---

## 15. Evaluation actor creation — fixed evaluation contract

### 15.1 Endpoint and enablement

```http
POST /api/eval/actors
Content-Type: application/json
```

This endpoint is a test hook, not a general production user-registration API. It must be enabled only when:

```env
ENABLE_EVAL_ENDPOINTS=true
```

When the flag is false or absent, the route should not be exposed or must return a consistent `404 NOT_FOUND`/disabled response. The deployment used by the evaluator must set it to `true`.

The endpoint should also be restricted to the evaluation environment/network when practical. Do not permit arbitrary production callers to mint privileged test actors.

### 15.2 Exact request shape

```json
{
  "riders": 100,
  "restaurants": 10,
  "customers": 50,
  "near": {
    "lat": 17.3850,
    "lng": 78.4867
  },
  "rider_capacity": 2
}
```

| Field | Type | Required | Validation |
|---|---|---:|---|
| `riders` | Integer | Yes | Non-negative; bounded by an evaluation safety maximum |
| `restaurants` | Integer | Yes | Non-negative; bounded by an evaluation safety maximum |
| `customers` | Integer | Yes | Non-negative; bounded by an evaluation safety maximum |
| `near.lat` | Number | With `near` | Finite, [-85, 85]. Without `near`: central Hyderabad |
| `near.lng` | Number | With `near` | Finite, [-180, 180] |
| `rider_capacity` | Integer | No | Positive bounded integer; applied to created riders. Default 2 |

The `near` coordinate supplies the seed location for generated riders and restaurants, which are placed within 1.5 km of it.

### 15.3 Exact response shape

```json
{
  "riders": [
    {
      "id": "<rider-uuid>",
      "token": "<rider-jwt>",
      "capacity": 2
    }
  ],
  "restaurants": [
    {
      "id": "<restaurant-uuid>",
      "token": "<restaurant-jwt>"
    }
  ],
  "customers": [
    {
      "id": "<customer-uuid>",
      "token": "<customer-jwt>"
    }
  ]
}
```

Compatibility requirements:

- The top-level fields must be exactly `riders`, `restaurants`, and `customers`.
- Rider objects must include `id`, `token`, and `capacity`.
- Restaurant objects must include `id` and `token`.
- Customer objects must include `id` and `token`.
- Tokens must be valid JWTs accepted by the ordinary authentication middleware.
- Created actor IDs must refer to persisted database records and role-specific profiles.
- Created riders must be initialized with the requested capacity and `active_order_count = 0`.
- Created riders must be written to Redis (`riders:geo:city`, `riders:last_seen`, `rider:location:{rider_id}`) with the current server time, so they are dispatchable immediately. They go offline after 60 seconds without a ping, like any rider.
- Created restaurants must have a default menu of available items.
- Test actor tokens should have an lifetime of `EVAL_TOKEN_EXPIRE_MINUTES` (default 24 hours) and must not be treated as production credentials.

Do not require an additional secret/header from the evaluator unless the assignment changes. Keep the given path, input keys, and output keys exactly as shown.

---

## 16. AI support endpoint

### 16.1 Contract

```http
POST /api/support/ask
Authorization: Bearer <access-token>
Content-Type: application/json
```

**Purpose:** Answer customer questions such as “Where is my order?” and “Why is it late?” using authorized backend tool calls and actual order/dispatch/location data. It also supports operational delay classification for an authorized admin/operations actor.

### 16.2 Customer request

```json
{
  "order_id": "<order-uuid>",
  "question": "Where is my order?"
}
```

| Field | Type | Required | Rules |
|---|---|---:|---|
| `order_id` | UUID string | Yes, except for customers | Must be accessible to caller. A customer who leaves it out asks about their latest order |
| `question` | String | Yes for `CUSTOMER_SUPPORT` | 1–2,000 characters |
| `mode` | String | No | `CUSTOMER_SUPPORT` (default) or `DELAY_CLASSIFICATION` (admin only) |

A customer cannot ask for arbitrary order IDs. The API derives the caller identity from JWT and applies order authorization before providing any data to the LLM tools.

### 16.3 Success response

```json
{
  "order_id": "<order-uuid>",
  "answer": "Your order has been picked up. The latest estimate is approximately 8 minutes.",
  "grounded": true,
  "evidence": [
    {
      "source": "order_status",
      "value": "PICKED_UP",
      "observed_at": "2026-12-21T14:48:05Z"
    },
    {
      "source": "eta",
      "value": 8,
      "unit": "minutes",
      "observed_at": "2026-12-21T14:48:10Z"
    }
  ]
}
```

The `evidence` field should contain safe summaries of actual tool results, not raw database rows or private customer details.

### 16.4 Tool-call contract

The AI orchestrator may invoke only server-defined tools, such as:

- `get_order_status(order_id)`
- `get_order_timeline(order_id)`
- `get_rider_location(order_id)`
- `get_order_eta(order_id)`
- `get_dispatch_diagnostics(order_id)`
- `classify_delay(order_id)`

As built, the tools take no arguments: the server binds them to one order after authorizing the caller, so the model cannot name another.

Tool implementations enforce authorization independently; they must not trust an order ID simply because the LLM requested it. The model must not receive direct database credentials or arbitrary SQL execution.

If the backend cannot retrieve the status or location, the answer must state that the current information is unavailable. The model must not infer a current status from an old conversation or fabricate a rider location/ETA.

### 16.5 Delay classification

An authorized operations request may return:

```json
{
  "order_id": "<order-uuid>",
  "delay_reason": "RIDER_TIMEOUT",
  "summary": "Three sequential offers expired before a rider accepted.",
  "evidence": {
    "offers_sent": 3,
    "offers_expired": 3
  },
  "confidence": "HIGH"
}
```

Allowed v1 categories:

- `RESTAURANT_DELAY`
- `RIDER_UNAVAILABLE`
- `RIDER_TIMEOUT`
- `PICKUP_DELAY`
- `DELIVERY_DELAY`
- `PAYMENT_DELAY`
- `UNKNOWN`

A kitchen is late (`RESTAURANT_DELAY`) once it misses the time it promised. The classification must be supported by timeline/dispatch evidence. Deterministic rules should establish the evidence/category where possible; the LLM may summarize it. A `confidence` label is qualitative and must not be represented as a calibrated probability unless calibration exists.

Every customer answer also carries `delay_reason`: one of these categories, or `null` when no stage has run over. `message` or `query` is accepted in place of `question`.

### 16.6 Errors

- `401 UNAUTHORIZED`: missing/invalid token.
- `403 FORBIDDEN` or `404 ORDER_NOT_FOUND`: caller cannot access the order.
- `422 VALIDATION_ERROR`: invalid question or request.
- `503 AI_SUPPORT_UNAVAILABLE`: the order data itself cannot be read. A model outage alone is not an error (Section 16.7).

### 16.7 Fallback and status check

- **Model unavailable, timed out, or not configured:** return `200` with an answer built from the tool results by a fixed template, and `"generated_by": "template"`. Model-written answers carry `"generated_by": "model"`.
- **Status check:** before returning a model answer, the server compares any order status it states with the status from the tools. The same applies to numbers no tool returned and arrival times that differ from the ETA. The time the restaurant promised may be given for the food, but not as an arrival time. On a mismatch, or if the model answered without calling a tool, the answer is discarded and the template answer is returned.

---

## 17. SSE live tracking endpoint

### 17.1 Contract

```http
GET /api/orders/{order_id}/track
Authorization: Bearer <customer-jwt>
Accept: text/event-stream
```

The path and method are fixed by the problem statement. SSE is the chosen v1 transport.

### 17.2 Authorization

The API must authenticate and authorize before sending any order/rider data. Customers may track only their own orders. Restaurant, rider, and admin access follows the matrix in Section 4. Do not expose precise rider coordinates to unrelated users.

### 17.3 Browser authentication

Native browser `EventSource` does not provide a general custom-header facility. Tokens from `/api/eval/actors` are therefore also accepted here as `?token=`; the token of a real session is not, because addresses end up in logs and browser history. The frontend may use:

1. `fetch()` with an Authorization header and stream parsing; or
2. a secure HttpOnly same-site session cookie.

Do not put a long-lived JWT in the query string. If a short-lived one-time stream ticket is implemented, it must be single-use, narrowly scoped to one order, short-lived, and never logged.

### 17.4 Response headers

```http
Content-Type: text/event-stream
Cache-Control: no-cache, no-transform
Connection: keep-alive
X-Accel-Buffering: no
```

### 17.5 Event types

The v1 stream may emit:

- `snapshot`
- `assignment`
- `location`
- `eta`
- `status`
- `location_stale`
- `heartbeat`

Example:

```text
event: snapshot
data: {"order_id":"<order-uuid>","status":"PICKED_UP","tracking_state":"LIVE"}

```

Event payload definitions and complete examples are in Document 05. Each event must be valid JSON in the `data:` field. End each SSE event with a blank line.

### 17.6 Initial snapshot and reconnect behaviour

- Authorize the order before opening the stream.
- Establish event subscriptions before or atomically with snapshot acquisition so a transition is not missed between the snapshot and subscription.
- Send a current snapshot first.
- Send subsequent live events.
- Send periodic heartbeat comments/events to keep intermediaries from closing an idle connection.
- On disconnect, release subscriptions and associated resources.
- On reconnect, obtain a fresh authoritative snapshot and resume live delivery.

Redis Pub/Sub is transient. V1 does not promise replay of every missed GPS ping. The snapshot is the recovery mechanism. Durable order status and assignment changes remain represented in PostgreSQL and the transactional outbox.

The stream also closes when the access token expires; reconnect with a new token. `503 TRACKING_UNAVAILABLE` means Redis cannot be reached or the process has reached its connection limit.

### 17.7 Terminal states

After `DELIVERED` or `CANCELLED`, send the final state event and close the stream gracefully after a short flush period. Clients may still call `GET /api/orders/{id}` for the durable final representation.

---

## 18. Supporting operational endpoints

The following endpoints are not explicitly required by the evaluator but may be implemented when needed. They must not replace or rename fixed paths.

| Method | Path | Purpose | Priority |
|---|---|---|---|
| `GET` | `/health/live` | Process liveness | Required for deployment health |
| `GET` | `/health/ready` | Dependency readiness | Required for deployment health |
| `GET` | `/metrics` | Prometheus metrics, if enabled | Recommended |
| `GET` | `/api/restaurants/{restaurant_id}/orders` | Restaurant's order queue | Optional client support |
| `GET` | `/api/admin/dispatch/orders/{order_id}` | Authorized dispatch diagnostics | Optional operations support |

Do not add operational endpoints to the public API without applying appropriate access control. Health endpoints must not expose secrets, environment variables, connection strings, or detailed internal dependency errors.

---

## 19. OpenAPI and Swagger requirements

### 19.1 Required URLs

FastAPI must expose:

| URL | Purpose |
|---|---|
| `/openapi.json` | OpenAPI schema document |
| `/docs` | Swagger UI |
| `/redoc` | ReDoc UI, if enabled |

The assignment explicitly requires `/docs`.

### 19.2 OpenAPI quality requirements

Every public endpoint should define:

- Summary and meaningful description.
- Request body schema where applicable.
- Path and header parameters.
- JWT security requirement for authenticated operations.
- Success response schema.
- Relevant error response schemas.
- Examples for important workflows.
- SSE response media type for tracking.

Do not document the payment webhook as bearer-authenticated. Document its `X-Signature` header instead. Document `/api/eval/actors` as environment-gated.

### 19.3 Shared OpenAPI schemas

At minimum, define reusable schemas for:

- `ErrorResponse`
- `ValidationErrorResponse`
- `OrderSummary`
- `OrderStatus`
- `PaymentStatus`
- `CreateOrderRequest`
- `CreateOrderResponse`
- `UpdateOrderStatusRequest`
- `RiderLocationRequest`
- `RiderLocationResponse`
- `RiderOffersResponse`
- `AcceptOfferResponse`
- `PaymentWebhookRequest`
- `PaymentWebhookResponse`
- `EvalActorsRequest`
- `EvalActorsResponse`
- `SupportAskRequest`
- `SupportAskResponse`

### 19.4 SSE schema caveat

OpenAPI can document the tracking endpoint's `text/event-stream` response and the event payload models, but generated Swagger UI is not a full interactive SSE client. Include event examples and client connection instructions in the README.

---

## 20. Idempotency and retry summary by endpoint

| Endpoint | Retry behaviour |
|---|---|
| `POST /api/orders` | Requires `Idempotency-Key`; same key/same request returns original order, same key/different request conflicts |
| `POST /api/orders/{id}/status` | Repeated already-completed same transition returns current state without duplicate event/side effect |
| `POST /api/riders/{id}/location` | Latest accepted ping replaces previous location; out-of-order sequence should be rejected/ignored according to location policy |
| `POST /api/riders/{id}/offers/{offer_id}/accept` | Only first valid atomic acceptance can succeed; subsequent attempts return accepted/current state or conflict without another assignment |
| `POST /api/payments/webhook` | Unique provider event ID; duplicate event returns 2xx acknowledgement without repeating payment operation |
| `GET` endpoints | Safe to repeat subject to authorization and freshness |
| SSE reconnect | Re-authorize and emit a fresh snapshot; no promise of replaying all transient GPS events |

If an API times out after the database commit but before the client receives the response, a retry must reveal the committed outcome rather than apply the operation again.

---

## 21. Security and privacy requirements

1. Enforce TLS in deployed environments.
2. Never accept role or actor identity from a request body when JWT already identifies the caller.
3. Apply resource-level authorization to every order, rider, and restaurant endpoint.
4. Keep evaluation actor creation disabled outside the evaluation deployment.
5. Verify webhook HMAC against raw bytes and validate timestamp tolerance.
6. Use constant-time signature comparison.
7. Keep JWT and webhook secrets in environment/secret management, never in source control.
8. Do not log Authorization headers, passwords, raw webhook signatures, or complete private addresses.
9. Do not expose precise rider coordinates to users unrelated to an order.
10. Apply request-size limits, input validation, and the rate limits in Section 21.1.
11. Restrict CORS to known frontend origins; do not use wildcard origins with credentials.
12. Ensure SSE subscriptions are removed when connections close and are scoped to the authorized order.
13. Validate AI tool access independently of model-generated tool arguments.
14. Avoid returning internal exceptions, SQL, stack traces, or infrastructure hostnames in public errors.

---

### 21.1 Rate limits

Redis fixed-window counters, one minute wide. Exceeding a limit returns `429 RATE_LIMITED` with a `Retry-After` header.

| Scope | Variable | Default per minute |
|---|---|---:|
| Each authenticated user | `RATE_LIMIT_USER_PER_MINUTE` | 600 |
| Location pings, each rider | `RATE_LIMIT_LOCATION_PER_MINUTE` | 120 |
| AI support, each user | `RATE_LIMIT_SUPPORT_PER_MINUTE` | 30 |
| Sign-in requests, each IP | `RATE_LIMIT_AUTH_PER_MINUTE` | 30 |

Signed webhooks, evaluation hooks, and health checks are not limited, because an evaluator sends all of its traffic from one address. Accounts from the evaluation hook get ten times the per-user limits. If Redis is unavailable, ordinary requests are allowed, but signing in returns 503, because guessing passwords and codes must stay limited. The limits on codes and wrong passwords are in Document 11.

## 22. API observability and correlation

Every HTTP request should receive or propagate a request ID. Return it in a response header:

```http
X-Request-ID: <opaque-request-id>
```

Include it in structured logs and the common error envelope.

Recommended API metrics:

- `http_requests_total{method,route,status}`
- `http_request_duration_seconds{method,route}`
- `http_validation_errors_total{route}`
- `http_authorization_failures_total{route}`
- `payment_webhook_requests_total{result}`
- `payment_webhook_duplicates_total`
- `rider_location_requests_total{result}`
- `sse_connections_active`
- `sse_events_sent_total{event_type}`
- `support_requests_total{result}`

Avoid high-cardinality metric labels such as raw order IDs, rider IDs, customer IDs, or request IDs.

---

## 23. Contract test checklist

The following tests should be automated and run in CI. The evaluation contract cases are marked **EVALUATOR-CRITICAL**.

### 23.1 Authentication and authorization

- [ ] Missing token on a protected endpoint returns `401` in the common error format.
- [ ] Expired/invalid JWT is rejected.
- [ ] Customer cannot read another customer's order.
- [ ] Restaurant cannot modify another restaurant's order.
- [ ] Rider cannot submit a location for another rider ID.
- [ ] Rider cannot accept another rider's offer.
- [ ] Customer cannot open another customer's tracking stream.
- [ ] Admin override paths are explicit and audited.

### 23.2 Orders and state transitions

- [ ] **EVALUATOR-CRITICAL:** `POST /api/orders` accepts a valid customer JWT and `Idempotency-Key`.
- [ ] **EVALUATOR-CRITICAL:** Order response includes `id`, `status`, and `total`.
- [ ] Same idempotency key and same body creates one order.
- [ ] Same idempotency key and different body returns `409 IDEMPOTENCY_CONFLICT`.
- [ ] Concurrent same-key requests create one order.
- [ ] Restaurant cannot accept before payment succeeds.
- [ ] Illegal transition is rejected.
- [ ] `READY` transition commits an outbox event; the HTTP request does not run dispatch inline.
- [ ] Cancellation releases any active assignment/capacity exactly once according to Document 03.

### 23.3 Rider location

- [ ] **EVALUATOR-CRITICAL:** Minimal `{ "lat": ..., "lng": ... }` payload is accepted.
- [ ] Invalid coordinates and non-finite values are rejected.
- [ ] Rider/path identity mismatch is rejected.
- [ ] Server receipt time, not client time, controls 60-second freshness.
- [ ] Out-of-order location sequence cannot overwrite a newer accepted location.
- [ ] Redis failure does not return a false success response.

### 23.4 Dispatch offers

- [ ] **EVALUATOR-CRITICAL:** `GET /api/riders/{id}/offers` returns top-level `offers` with `offer_id` and `order_id`.
- [ ] Empty offers response is exactly `{"offers": []}`.
- [ ] Only the authenticated rider can read their offers.
- [ ] Offer acceptance rejects an expired offer.
- [ ] Concurrent acceptance cannot create two active assignments.
- [ ] Concurrent acceptance for two orders cannot exceed rider capacity.
- [ ] A successful acceptance increments active capacity once.
- [ ] Delivery/cancellation decrements active capacity once.

### 23.5 Payment webhook

- [ ] **EVALUATOR-CRITICAL:** Endpoint is exactly `POST /api/payments/webhook`.
- [ ] **EVALUATOR-CRITICAL:** Deployment reads `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test` for the evaluation environment.
- [ ] **EVALUATOR-CRITICAL:** Test helper signs `t + "." + raw_body` with HMAC-SHA256 and the request verifies.
- [ ] Signature is computed over raw bytes, not re-serialized JSON.
- [ ] Invalid signature is rejected.
- [ ] Expired/future timestamp outside tolerance is rejected.
- [ ] Duplicate event ID is acknowledged without repeating payment processing.
- [ ] Wrong amount is rejected.
- [ ] Payment success does not set order status to `ACCEPTED` automatically.

### 23.6 Tracking and support

- [ ] **EVALUATOR-CRITICAL:** `GET /api/orders/{id}/track` returns `text/event-stream` for an authorized order.
- [ ] First event is a current snapshot.
- [ ] Status, assignment, location, and ETA events use documented event names and JSON payloads.
- [ ] Reconnect returns a fresh snapshot.
- [ ] Terminal order state closes the stream gracefully.
- [ ] Support endpoint retrieves current order information through tools.
- [ ] Support endpoint never fabricates a status when tools fail.
- [ ] Customer cannot use the support endpoint to retrieve another customer's order.

### 23.7 Evaluation actors

- [ ] **EVALUATOR-CRITICAL:** `POST /api/eval/actors` is available when `ENABLE_EVAL_ENDPOINTS=true`.
- [ ] **EVALUATOR-CRITICAL:** Request accepts `riders`, `restaurants`, `customers`, `near.lat`, `near.lng`, and `rider_capacity`.
- [ ] **EVALUATOR-CRITICAL:** Response contains `riders`, `restaurants`, and `customers` arrays with the exact required fields.
- [ ] Returned tokens authenticate through the normal JWT middleware.
- [ ] Rider capacity equals the requested value and starts with zero active orders.
- [ ] Endpoint is disabled when the environment flag is false.

---

## 24. Requirement traceability

| Assignment requirement | API contract location |
|---|---|
| `POST /api/orders` + Idempotency-Key | Section 8 |
| `POST /api/orders/:id/status` | Section 9 |
| `POST /api/riders/:id/location` | Section 11 |
| `POST /api/riders/:id/offers/:offerId/accept` | Section 13 |
| `GET /api/orders/:id` | Section 10 |
| `GET /api/orders/:id/track` | Section 17 |
| `/docs` OpenAPI | Section 19 |
| JWT and roles | Section 4 |
| One consistent error format | Section 6 |
| Rider offers test hook | Section 12 |
| Signed payment webhook | Section 14 |
| Evaluation actor hook | Section 15 |
| Order contains `id`, `status`, `total` | Sections 8 and 10 |
| AI support endpoint | Section 16 |

---

## 25. Implementation notes and decisions to confirm

The following items are explicit assumptions or implementation details that should be verified during implementation/testing:

1. **Webhook amount unit:** `data.amount` uses the same unit as `total` (Section 14.4).
2. **Webhook timestamp tolerance:** Initial default is 300 seconds. Keep configurable and ensure evaluator timestamps fall within the configured window.
3. **Order total serialization:** Emit a decimal major-unit `total` while storing integer `total_minor`. Use Decimal-safe serialization and document whether the JSON value is numeric or string; this document chooses a JSON number for compatibility with the brief.
4. **Evaluation actor limits:** Add safe upper bounds, but set them high enough for the stated 100-rider/300-order workload. Never silently create fewer actors than requested; return a validation error if limits are exceeded.
5. **Evaluation response strictness:** Preserve the exact required field names and keep the returned arrays/objects minimal to avoid brittle test mismatches.
6. **SSE client authentication:** Document whether the deployed demo uses fetch-streaming with bearer auth or secure cookies. Do not put long-lived JWTs in query parameters.
7. **Optional login flow:** Registration/login paths are supporting APIs; the evaluator may use the actor hook for test users. Do not make test actor creation depend on public registration.

Any change to a fixed path, required field, or required response shape requires an explicit assignment clarification and a corresponding contract-test update.

---

## 26. Definition of done

Document 06 is ready for implementation when:

- [ ] All exact assignment endpoint paths are represented.
- [ ] All test-hook request and response fields are represented exactly.
- [ ] Authentication and resource ownership rules are explicit.
- [ ] Request/response schemas are concrete enough to implement with Pydantic.
- [ ] Status and error codes are consistent.
- [ ] Webhook raw-body HMAC behaviour is unambiguous.
- [ ] SSE transport, event names, auth, and reconnect behaviour are documented.
- [ ] `/docs` and `/openapi.json` are specified.
- [ ] Contract tests cover the evaluator-critical paths.
- [ ] Any remaining assumptions are visible rather than silently embedded in code.

**End of Document 06 — API Contracts & OpenAPI Specification.**
