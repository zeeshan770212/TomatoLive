# Tomato Live

Food delivery for one city: orders, payments, rider dispatch, and live tracking, with web apps for
customers, restaurants, riders, and operations.

**Status:** An order can go from placed to delivered while the customer watches: accounts, menus,
idempotent orders, signed payment webhooks, rider locations, dispatch, live tracking with an ETA,
itemised bills with delivery fees, GST, sizes, add-ons, and coupons, AI support, and separate accounts for customers, restaurants, riders, and staff all work.
An order that waits too long for payment, the restaurant, the food, or a rider is cancelled by itself.
`scripts/simulator.py` puts the whole system under load. The plans are in [Document 09](docs/09-implementation-plan-and-backlog.md)
and [Document 10](docs/10-product-plan.md).

## Run it

Needs Docker with Compose v2.

```bash
cp .env.example .env
docker compose up --build --wait
```

| URL | Purpose |
|---|---|
| <http://localhost:8000> | The web apps |
| <http://localhost:8025> | Every email the app sends; nothing leaves your computer |
| <http://localhost:8000/docs> | OpenAPI documentation |
| <http://localhost:8000/health/live> | The process is running |
| <http://localhost:8000/health/ready> | PostgreSQL and Redis are reachable |
| <http://localhost:8000/metrics> | Prometheus metrics |

One image runs four processes: `api`, `worker`, `scheduler`, and a one-shot `migrate` that
finishes before the others start. PostgreSQL and Redis are not published to the host.

## Accounts

| Who | Page | How they get in | Before they can work |
|---|---|---|---|
| Customer | `/login` | Google, or a 6-digit code by email; no password | Nothing |
| Restaurant | `/restaurant` | Google, or email and password; one account per restaurant | Confirm the email, send food licence details, be approved |
| Rider | `/rider` | Google, or email and password; one phone at a time | Confirm the email, send vehicle details, be approved |
| Staff | `/ops` | Password, then an authenticator app | Be invited by a super admin |

Codes arrive in the local inbox at <http://localhost:8025>. Create the first super admin, then sign
in at `/ops` to link an authenticator app and approve applications:

```bash
docker compose exec api python -m app.modules.auth.create_admin admin@example.com
```

Support staff can look, operations staff can also approve, suspend, and block, and super admins also
manage the team and read the audit log. Details are in
[Document 11](docs/11-accounts-and-roles.md). To send real email, set `EMAIL_PROVIDER=smtp` and the
`SMTP_` settings in `.env`.

### Sign in with Google

Off until you add your own keys. In [Google Cloud](https://console.cloud.google.com/auth/clients):

1. Create a project, then fill in the consent screen as **External** with your app's name.
2. Create an OAuth client of type **Web application**. Under **Authorized redirect URIs**, add
   `http://localhost:8000/api/auth/google/callback`. When you deploy, also add
   `https://your-address/api/auth/google/callback`.
3. Put the client ID and secret in `.env` as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. On a
   server, also set `PUBLIC_URL` to its `https://` address. Restart the app.
4. Under **Audience**, press **Publish app**. Until then only the test users you list can sign in.

### Payments

Until you add keys, every payment is approved at once and no money moves. To use Razorpay's payment
window, still without real money:

1. Create an account on [Razorpay's dashboard](https://dashboard.razorpay.com) and switch it to
   **Test Mode**. Under **Account & Settings**, **API Keys**, generate a key.
2. Put both parts in `.env` as `RAZORPAY_KEY_ID` (it starts with `rzp_test_`) and
   `RAZORPAY_KEY_SECRET`, then restart the app. Live keys are refused.
3. Pay with the UPI ID `success@razorpay`, or `failure@razorpay` to see a failure. Razorpay also
   lists [test cards](https://razorpay.com/docs/payments/payments/test-card-details/).
4. Once the app has a public address, add a webhook on the dashboard, in test mode, for
   `https://your-address/api/payments/razorpay/webhook` with the events `payment.captured`,
   `order.paid`, `refund.processed`, and `refund.failed`. Put its secret in `.env` as
   `RAZORPAY_WEBHOOK_SECRET`. Without it, the worker asks Razorpay about open payments instead.

Cancelling a paid order refunds it automatically. Refused refunds appear under **Refunds** at `/ops`.
Razorpay receives the customer's name, email, and phone number to fill in its form. Card details never
reach this app.

The evaluators' webhook, `POST /api/payments/webhook`, keeps working for accounts made through
`/api/eval/actors`. With Razorpay on, it cannot pay for anyone else's order.

## The web apps

| Page | For |
|---|---|
| `/`, `/restaurants`, `/checkout`, `/orders`, `/account` | Customers: find food by area, dish, or cuisine, choose sizes and add-ons, use a coupon, see the full bill, order, follow the rider on a map, order again, ask AI support |
| `/restaurant` | Accept orders with a preparation time or decline them, mark them ready, and see when the rider arrives; edit the menu, sizes and add-ons, photos, cuisines, and opening hours; pause orders |
| `/rider` | Go online, accept offers, get directions, pick up and deliver |
| `/ops` | Every rider and order on one map, which orders are late and why, cancelling a stuck order, approvals, customers, coupons, refunds, team, audit log |

Anyone can browse; an account is needed only at checkout. Customers see only restaurants that signed
up, were approved by staff, and have a dish on sale, so **a new installation starts with an empty
list**. To fill it: add a restaurant at `/restaurant`, read its code in the inbox at
<http://localhost:8025>, send the licence details, approve it at `/ops`, and add dishes. The rider app
sends the device's real position, so allow location when it asks.

Payment is in test mode, and checkout says so. Until you [set up Razorpay](#payments), the Pay button
is approved at once. Maps come from OpenStreetMap, so they need an internet connection.

To work on the pages with live reload, start the stack, then run `npm install` and `npm run dev` in
`web/`.

## Try an order with curl

Set `ENABLE_EVAL_ENDPOINTS=true` in `.env` and restart, then run this with `jq` installed:

```bash
API=http://localhost:8000
JSON='Content-Type: application/json'

ACTORS=$(curl -s $API/api/eval/actors -H "$JSON" -d '{"riders":1,"restaurants":1,"customers":1,"near":{"lat":17.385,"lng":78.4867},"rider_capacity":2}')
CUSTOMER="Authorization: Bearer $(echo "$ACTORS" | jq -r '.customers[0].token')"
RESTAURANT="Authorization: Bearer $(echo "$ACTORS" | jq -r '.restaurants[0].token')"
RESTAURANT_ID=$(echo "$ACTORS" | jq -r '.restaurants[0].id')

ORDER=$(curl -s $API/api/orders -H "$CUSTOMER" -H "$JSON" -H "Idempotency-Key: $(uuidgen)" -d "{\"restaurant_id\":\"$RESTAURANT_ID\"}")
ORDER_ID=$(echo "$ORDER" | jq -r .id)

# Pay: sign "<timestamp>.<body>" the way the payment provider does.
T=$(date +%s)
BODY="{\"id\":\"evt_$T\",\"type\":\"payment.succeeded\",\"data\":{\"order_id\":\"$ORDER_ID\",\"amount\":$(echo "$ORDER" | jq .total)}}"
SIGNATURE=$(printf '%s.%s' "$T" "$BODY" | openssl dgst -sha256 -hmac whsec_aiopen_r2_test | sed 's/.*= *//')
curl -s $API/api/payments/webhook -H "$JSON" -H "X-Signature: t=$T,v1=$SIGNATURE" -d "$BODY"

curl -s $API/api/orders/$ORDER_ID/status -H "$RESTAURANT" -H "$JSON" -d '{"status":"ACCEPTED"}' | jq .status
curl -s $API/api/orders/$ORDER_ID/status -H "$RESTAURANT" -H "$JSON" -d '{"status":"READY"}' | jq .status

# Within about a second the nearest rider has an offer. Accept it and deliver.
RIDER="Authorization: Bearer $(echo "$ACTORS" | jq -r '.riders[0].token')"
RIDER_ID=$(echo "$ACTORS" | jq -r '.riders[0].id')
sleep 3
OFFER_ID=$(curl -s $API/api/riders/$RIDER_ID/offers -H "$RIDER" | jq -r '.offers[0].offer_id')
curl -s -X POST $API/api/riders/$RIDER_ID/offers/$OFFER_ID/accept -H "$RIDER" | jq .status
curl -s $API/api/orders/$ORDER_ID/status -H "$RIDER" -H "$JSON" -d '{"status":"PICKED_UP"}' | jq .status
curl -s $API/api/orders/$ORDER_ID/status -H "$RIDER" -H "$JSON" -d '{"status":"DELIVERED"}' | jq .status
```

Riders go offline 60 seconds after their last ping, so run it in one go.

## Track an order live

`GET /api/orders/{id}/track` is a Server-Sent Events stream. Run this before the restaurant accepts
the order above to watch everything arrive:

```bash
curl -N $API/api/orders/$ORDER_ID/track -H "$CUSTOMER"
```

| Event | Sent |
|---|---|
| `snapshot` | First, and again whenever the server may have missed something |
| `status` | On each status change, within one to two seconds |
| `assignment` | When a rider accepts |
| `location` | With every rider ping |
| `eta` | With every rider ping, and on assignment and pickup |
| `location_stale` | When the rider has been silent for 60 seconds |
| `heartbeat` | Every 15 seconds |

The stream closes after `DELIVERED` or `CANCELLED`. After any other disconnect, reconnect and the new
`snapshot` has the current state. Browsers' `EventSource` cannot send the `Authorization` header, so
use `fetch` and read the response body as a stream.

### Maps, addresses, and directions

Customers and restaurants search for their address or use their GPS, then place a pin on the exact
building. Riders get turn-by-turn directions, first to the restaurant and then to the customer, and a
new route if they leave it.

It works without keys, using three free public services. All are for light use, so run your own or pay
for one before you have many real customers:

| Service | Setting in `.env` | Used for | Is sent |
|---|---|---|---|
| [Photon](https://photon.komoot.io) | `GEOCODING_URL` | Address search | What people type, and the points they choose |
| [OSRM](https://project-osrm.org) | `ROUTING_URL` | Routes and turns | Positions of riders, restaurants, and customers |
| [OpenStreetMap](https://www.openstreetmap.org) | | The map's background | The area on screen, by the browser itself |

None is sent names, order numbers, or accounts. Set `GEOCODING_URL` or `ROUTING_URL` to `off` to stop
using it: people then pick an area and move the pin, and routes are straight dashed lines. Phones share
their location only with `https://` sites (and `localhost`).

The ETA is approximate: straight-line distance times 1.3, at 20 km/h. Before pickup it includes the
trip to the restaurant and 3 minutes of handling. It is `null` when the rider's position is unknown.

## Ask about an order

```bash
curl -s $API/api/support/ask -H "$CUSTOMER" -H "$JSON" -d "{\"order_id\":\"$ORDER_ID\",\"question\":\"Why is it late?\"}" | jq
```

It works without an AI: answers are then written from the order data, and say
`"generated_by": "template"`. To have an AI write them, get a free key from
[Google AI Studio](https://aistudio.google.com/api-keys), set these in `.env`, and run
`docker compose up -d` again:

```
AI_PROVIDER=gemini
AI_API_KEY=<your key>
AI_MODEL=gemini-3.5-flash-lite
```

`AI_PROVIDER=groq` also works, with a Groq key and model.

- **Grounded:** the AI reads the order through six read-only tools. They take no order ID, so a
  question cannot make it look at someone else's order.
- **Checked:** an answer is replaced by the plain one if it used no tool, claims a status the order
  is not in, or contains a number no tool returned. The check looks at wording, so it is a safety
  net rather than a proof, and it rejects some correct answers too. In other languages it only
  checks numbers and status names such as `DELIVERED`.
- **Always answers:** the plain answer is also used if the AI fails, runs out of quota, or takes
  over 20 seconds.
- **Private:** the AI provider gets the question, status, times, distance, and ETA. It gets no
  names, addresses, coordinates, or IDs, unless the customer types them. Google may use what free
  accounts send, so use a paid plan for real customers.

Admins can add `"mode": "DELAY_CLASSIFICATION"` to get the delay reason and its evidence. Fixed rules
decide it, not the AI: the stage that ran furthest over its expected time is the reason. Each result
is saved.

## How dispatch avoids double assignment

- **One rider per order:** accepting locks the order, its dispatch session, the offer, and the
  rider in PostgreSQL, then checks everything again before assigning. Every other code path takes
  the same locks in the same order. A unique index on active assignments backs this up.
- **Never over capacity:** the rider row is locked while its order count is checked and raised, and
  a `CHECK` constraint backs this up. Open offers also hold a slot, so a burst spreads across riders.
- **Late accepts:** the database clock decides. After 30 seconds the rider gets `409 OFFER_EXPIRED`
  and the order goes to the next nearest rider, even if no background job has noticed yet.
- **Nobody available:** the search widens from 3 km to 8 km, then starts again every 5 seconds.
- **Lost jobs:** search state lives in PostgreSQL. If Redis loses a job, it is sent again within
  about 30 seconds.

## How background work and locations behave

- **Events:** a status change and its event commit in one PostgreSQL transaction. The scheduler
  publishes pending events every second. If the broker is down, events wait and are retried with
  backoff; none are dropped. Delivery is at least once, so consumers tolerate repeats.
- **Rider pings:** one atomic Redis script updates the search index, last-seen time, and latest
  position. PostgreSQL is read at most once per rider every 30 seconds, and never written.
- **Going offline:** 60 seconds without a ping removes a rider from search. Searches check the age
  themselves, so a late cleanup cannot offer an order to an offline rider. Orders the rider is
  already carrying are not affected.
- **Backlogs:** `/metrics` shows pending and failing events, queue depth, and riders online.

## Simulate a busy city

A script plays customers, restaurants, and moving riders through the public API, then checks that no
order had two riders and no rider held too many. It exits with 1 if anything was wrong. After the
steps in [Develop](#develop):

```bash
.venv/bin/python scripts/simulator.py
.venv/bin/python scripts/simulator.py --profile stress
```

The first plays 200 orders with 100 riders, some of whom ignore offers or vanish. The second plays 300
orders in 2 minutes with every accept sent twice. Each takes 2 to 5 minutes. It needs
`ENABLE_EVAL_ENDPOINTS=true`, and its test accounts and orders stay in the database. `--help` lists the
settings, including `--base-url` for a hosted copy.

Measured on a laptop on 27 December 2026, with rate limits on:

| | 200 orders, 100 riders | 300 orders in 2 minutes, 100 riders |
|---|---|---|
| Delivered | 200 | 300 |
| Orders given to two riders | 0 | 0 |
| Most orders one rider held | 2 of 2 | 2 of 2 |
| Requests refused by the rate limit | 0 | 0 |
| Ready to assigned, median and p95 | 1.1 s, 32.2 s | 1.0 s, 1.6 s |

The 32 seconds is an ignored offer running out its 30 seconds before the next rider is asked.

The API runs `WEB_CONCURRENCY` processes, 2 by default in Compose. Each uses up to one CPU core, about
100 MB of memory, and up to 20 database connections; set it to the number of cores you can spare.

## Develop

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv venv --python 3.12
uv pip sync requirements-dev.lock
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/pytest tests/unit
```

Integration tests need real PostgreSQL and Redis; this starts throwaway ones:

```bash
docker compose -f docker-compose.test.yml up -d --wait
.venv/bin/pytest -n 4 tests/integration
docker compose -f docker-compose.test.yml down
```

After changing dependencies in `pyproject.toml`, regenerate both lock files:

```bash
uv pip compile --universal --python-version 3.12 pyproject.toml -o requirements.lock
uv pip compile --universal --python-version 3.12 --extra dev -c requirements.lock pyproject.toml -o requirements-dev.lock
```

## Layout

| Path | Contents |
|---|---|
| `app/config.py` | Typed settings; startup fails on missing or unsafe values |
| `app/models.py` | Database schema as ORM models |
| `app/errors.py` | The error envelope used by every JSON endpoint |
| `app/infrastructure/` | Transactions, ordered row locks, outbox, Redis client and key names |
| `app/modules/` | One package per area: `auth`, `customers`, `onboarding`, `staff`, `catalog`, `pricing`, `orders`, `payments`, `locations`, `dispatch`, `tracking`, `support`, `operations`, `evaluation` |
| `app/workers/` | Celery app, tasks, and the outbox publisher |
| `scripts/simulator.py` | Plays a busy city through the public API and judges the result |
| `migrations/` | Alembic migrations, the only thing that creates tables |
| `web/` | The web apps: React and TypeScript, built into the image and served by the API |
| `docs/` | Design documents; start with [docs/README.md](docs/README.md) |
