# Tomato Live — Deployment, Testing & Operations Design

**Document ID:** TOMATO-OPS-007  
**Version:** 1.2  
**Status:** Implemented; where they differ, the code decides  
**Date:** 2026-12-21  
**Related documents:**

- `01-system-architecture.md`
- `02-database-design.md`
- `03-order-and-payment-lifecycle.md`
- `04-dispatch-engine-and-concurrency.md`
- `05-location-and-tracking.md`
- `06-api-contracts.md`

---

## 1. Purpose

This document defines how Tomato Live is built, configured, started, tested, deployed, observed, recovered, and handed over. It covers the running system; Documents 01 to 06 cover the design.

It covers:

- Local development and evaluation deployment using Docker Compose.
- Runtime processes and their commands.
- Configuration and secret management.
- Database migrations and startup ordering.
- Health checks and operational endpoints.
- CI validation and release workflow.
- Unit, integration, contract, concurrency, end-to-end, and load testing.
- The required 200-order / 100-rider simulator and the evaluator's 300-order / 100-rider dispatch workload.
- Metrics, structured logs, alerts, and runbooks.
- Backup, restore, recovery, and release-readiness procedures.

This is a practical single-city assignment deployment, not a claim that a single-server Compose stack is a highly available production platform. Production hardening and managed infrastructure are called out separately.

## 2. Operational goals

The deployment and test strategy must prove the system can:

1. Start repeatably from a clean checkout using documented commands.
2. Apply the database schema in a controlled, repeatable way.
3. Run the API, dispatch workers, scheduler, PostgreSQL, and Redis as separate processes.
4. Keep HTTP request handling separate from dispatch execution.
5. Survive duplicate queue delivery and worker retries without duplicate business effects.
6. Preserve order, payment, offer, and assignment correctness under concurrency.
7. Accept frequent rider GPS updates and remove stale riders from dispatch eligibility after 60 seconds.
8. Deliver authorized tracking updates over SSE and recover with a fresh snapshot after reconnect.
9. Verify signed payment webhooks and process an event ID only once.
10. Expose the exact evaluator hooks and API shapes documented in Document 06.
11. Produce enough operational evidence to diagnose a failed test or a stuck order.

## 3. Scope and non-goals

### 3.1 In scope

- One deployable codebase and one application image.
- Separate API, Celery worker, scheduler, and migration processes.
- PostgreSQL as the authoritative business datastore.
- Redis for GEO locations, last-seen indexes, queue transport, and ephemeral event distribution.
- Docker Compose for development and evaluation.
- Automated tests using real PostgreSQL and Redis for infrastructure-dependent behaviour.
- A deterministic simulator with configurable traffic and acceptance behaviour.

### 3.2 Out of scope for v1

- Multi-region active-active deployment.
- Kubernetes orchestration.
- Managed cloud database provisioning or Terraform.
- Full blue/green deployment automation.
- Real card processing or custody of payment credentials.
- Push notifications.
- Route optimization beyond two orders, and surge pricing.
- Long-term GPS trajectory storage.
- Guaranteed replay of every transient GPS event.

These can be introduced later without changing the core API and business invariants, provided the module contracts remain stable.

## 4. Runtime topology

### 4.1 Containers and responsibilities

Compose runs six long-running services plus a one-shot migration job. On a public server, `docker-compose.server.yml` adds `caddy` and leaves out `mailpit`.

| Service | Process | Responsibility | Persistent state |
|---|---|---|---|
| `api` | Uvicorn + FastAPI | REST APIs, webhook endpoint, SSE gateway, `/docs` | None locally; business state is in PostgreSQL/Redis |
| `worker` | Celery worker | Dispatch, offer expiry, outbox publication, order timeouts, refunds, and other scheduled work | None locally |
| `scheduler` | Celery Beat | Periodic sweeps and maintenance scheduling | None that matters; its schedule file is in `/tmp` |
| `migrate` | Alembic CLI | Applies schema migrations before application rollout | None |
| `postgres` | PostgreSQL | Authoritative relational business state | `postgres_data` volume |
| `redis` | Redis | GEO, last-seen, metadata, Celery broker, Pub/Sub, rate limits, map cache | `redis_data` volume for local/evaluation persistence configuration |
| `mailpit` | Mailpit | Local inbox that shows every email and delivers none (local only) | None |
| `caddy` | Caddy | HTTPS in front of the API (public server only) | Certificates |

The API, worker, scheduler, and migration job use the same application image. Their entry commands differ.

### 4.2 Runtime topology diagram

```mermaid
flowchart TB
    Clients[Customer, restaurant, rider, admin, evaluator]
    Provider[Razorpay in test mode, or the mock provider]
    subgraph Compose[Docker Compose network]
        API[api: FastAPI + Uvicorn]
        Worker[worker: Celery]
        Beat[scheduler: Celery Beat]
        Migration[migrate: Alembic one-shot]
        PG[(PostgreSQL)]
        Redis[(Redis)]
        API --> PG
        API --> Redis
        Worker --> PG
        Worker --> Redis
        Beat --> Redis
        Migration --> PG
    end
    Clients --> API
    Provider --> API
```

### 4.3 One image, multiple processes

The API and worker must not contain separate copies of business logic. They import the same service functions, but invoke them in different runtime contexts.

Example process commands:

```bash
# API
uvicorn app.main:app --host 0.0.0.0 --port 8000

# Celery worker
celery -A app.workers.celery_app:celery_app worker -Q dispatch,maintenance --concurrency 4

# Scheduler
celery -A app.workers.celery_app:celery_app beat --schedule /tmp/celerybeat-schedule

# One-shot migration
alembic upgrade head
```

The worker must name both queues. Without `-Q` it reads only `maintenance`, and no rider is searched for.

### 4.4 Process isolation and concurrency settings

- API concurrency is configured independently from worker concurrency.
- Celery worker concurrency must be load-tested against PostgreSQL connection limits and Redis capacity.
- Do not start a large number of Uvicorn workers by default. Compose runs two, because one process reached its limit near 300 authenticated reads per second and fell behind in the `one-account` simulator profile (Section 16.3). `WEB_CONCURRENCY` changes the number; PostgreSQL allows 200 connections, and each API process may use 20.
- API processes write their metrics to a shared directory (`PROMETHEUS_MULTIPROC_DIR`, created at each start), so any one of them can answer a scrape for all.
- Any in-memory state is process-local and must not be used for cross-process correctness, idempotency, dispatch locking, or realtime fan-out.
- SSE subscriptions must use Redis Pub/Sub or another shared event mechanism; a Python dictionary of subscribers is only a local connection registry within one API process.
- Celery tasks must be safe under at-least-once delivery.

## 5. Technology and version policy

Exact package versions are in `requirements.lock`:

| Concern | Technology | Version |
|---|---|---|
| Language | Python | 3.12 (`python:3.12-slim`) |
| HTTP framework, server | FastAPI, Uvicorn | Pinned in the lock file |
| Request schemas | Pydantic | 2 |
| Database access, migrations | SQLAlchemy, Alembic | SQLAlchemy 2 |
| Database | PostgreSQL | 17 (`postgres:17-alpine`) |
| Redis | Redis server, redis-py | 7.4 (`redis:7.4-alpine`) |
| Background jobs | Celery, with Redis as broker | Pinned in the lock file |
| Web apps | React, TypeScript, Vite | Pinned in `web/package-lock.json` |
| Tests | pytest, HTTPX | Pinned in `requirements-dev.lock` |
| Lint, format, types | Ruff, mypy | Pinned in `requirements-dev.lock` |
| Containers | Docker Engine, Compose v2 | |
| Containers | Docker Engine + Compose v2 | Use Compose Specification |

The lock files pin every Python package. Image tags pin the major or minor version. CI and the server install the same locked packages.

### 5.1 Database access model

Database access is synchronous SQLAlchemy 2. Service functions own their transactions through `transaction()` and `run_in_transaction()`. Only the live-tracking hub uses the asynchronous Redis client.

In every process:

- One request/task owns its own session.
- Sessions are not shared across concurrent requests or tasks.
- Transactions are short and explicit.
- No external network call is made while holding order/rider row locks.
- Commit/rollback and session close happen on every path.

## 6. Repository and build layout

```text
TomatoLive/
├── app/
│   ├── main.py, config.py, errors.py, models.py, observability.py
│   ├── api/               # health, metrics, web pages, shared field types
│   ├── modules/           # auth, customers, onboarding, staff, catalog, pricing, orders, payments,
│   │                      # locations, places, dispatch, tracking, support, operations, evaluation
│   ├── infrastructure/    # database, locks, outbox, redis, limits, email
│   └── workers/           # Celery app, tasks, outbox publisher
├── web/                   # customer, restaurant, rider, and staff apps
├── migrations/
├── tests/                 # unit/ needs no services; integration/ needs PostgreSQL and Redis
├── scripts/simulator.py
├── deploy/                # server setup, HTTPS, backups
├── docs/
├── .github/workflows/ci.yml
├── Dockerfile
├── docker-compose.yml, docker-compose.server.yml, docker-compose.test.yml
├── requirements.lock, requirements-dev.lock
├── ARCHITECTURE.md
└── README.md
```

API routes are thin; business rules live in the modules.

## 7. Configuration contract

### 7.1 Configuration rules

- Read configuration from environment variables using one typed settings object.
- Validate required settings at startup; fail fast on missing or malformed configuration.
- Do not commit `.env` files containing real credentials.
- Keep `.env.example` complete and safe to commit.
- Treat the assignment's evaluation webhook secret as a required evaluation setting, not a general production secret.
- Use explicit numeric units in variable names (`_SECONDS`, `_MS`, `_M`, `_KM`, `_KMPH`).
- Never silently fall back to an insecure secret in a non-development environment.

### 7.2 Canonical environment variables

These are all the settings of the application. Values are defaults for local development unless otherwise noted.

| Variable | Example / default | Required | Purpose |
|---|---|---:|---|
| `APP_ENV` | `development` | Yes | `development`, `test`, `evaluation`, or `production` |
| `APP_HOST` | `0.0.0.0` | No | Not used: the image always listens on `0.0.0.0` |
| `APP_PORT` | `8000` | No | Port that Compose publishes; the container always listens on 8000 |
| `SERVICE_NAME` | `api` | No | Process identity in logs and metrics: `api`, `worker`, `scheduler`, or `migrate` |
| `DATABASE_URL` | `postgresql://tomato:tomato@postgres:5432/tomato_live` | Yes | PostgreSQL connection |
| `DATABASE_POOL_SIZE` | `10` | No | Base SQLAlchemy pool size per process; tune against total process count |
| `DATABASE_MAX_OVERFLOW` | `10` | No | Temporary connections above pool size |
| `REDIS_URL` | `redis://redis:6379/0` | Yes | Redis data-plane connection for GEO, metadata and Pub/Sub |
| `CELERY_BROKER_URL` | `redis://redis:6379/1` | Yes | Celery broker; separate logical DB for key namespace isolation |
| `CELERY_RESULT_BACKEND` | empty | No | Not needed: task results are not used |
| `JWT_SECRET_KEY` | `replace-with-a-secure-secret` | Yes | JWT signing secret; generate a high-entropy value outside source control |
| `JWT_ALGORITHM` | `HS256` | No | JWT signing algorithm |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | `15` | No | Access token lifetime |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `30` | No | How long an unused session lasts; staff sessions always last 12 hours |
| `DATA_ENCRYPTION_KEY` | empty | Production | Encrypts authenticator secrets; without it, `JWT_SECRET_KEY` stands in |
| `EMAIL_PROVIDER` | `log` | Production: `smtp` | `smtp`, or `log` to write emails, codes included, to the log |
| `PUBLIC_URL` | `http://localhost:8000` | No | The address people open, without a path; Google sends them back to it |
| `GOOGLE_CLIENT_ID` | empty | No | Turns on sign-in with Google, together with the secret |
| `GOOGLE_CLIENT_SECRET` | empty | With the ID | From the same OAuth client in Google Cloud |
| `GOOGLE_ISSUER_URL` | `https://accounts.google.com` | No | Changed only to test against a stand-in |
| `EMAIL_FROM` | `Tomato Live <hello@tomato-live.invalid>` | No | Sender of every email |
| `SMTP_HOST` | `localhost` | With `smtp` | Mail server; Compose uses its local inbox, `mailpit` |
| `SMTP_PORT` | `1025` | No | Mail server port |
| `SMTP_USERNAME` | empty | No | Mail server account |
| `SMTP_PASSWORD` | empty | No | Mail server password |
| `SMTP_STARTTLS` | `false` | Production: `true` | Encrypt the connection to the mail server |
| `PASSWORD_HASH_SCHEME` | `argon2id` | No | Password hashing policy |
| `PAYMENT_WEBHOOK_SECRET` | `whsec_aiopen_r2_test` | Yes for evaluation | Exact test secret required by the assignment |
| `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` | `300` | No | Accepted webhook timestamp window |
| `RAZORPAY_KEY_ID` | empty | No | Turns on Razorpay, together with the secret. Only test keys (`rzp_test_...`) are accepted |
| `RAZORPAY_KEY_SECRET` | empty | With the key ID | Signs in to Razorpay's API and checks payments that the browser reports |
| `RAZORPAY_WEBHOOK_SECRET` | empty | No | Checks Razorpay's events; without it the worker asks Razorpay instead |
| `RAZORPAY_API_URL` | `https://api.razorpay.com/v1` | No | Changed only to test against a stand-in |
| `ENABLE_EVAL_ENDPOINTS` | `false` normally; `true` in evaluator deployment | Yes | Enables the exact `/api/eval/actors` hook |
| `ENABLE_TEST_LOGINS` | `false` | No | The public logins listed in the README; refused in production |
| `EVAL_MAX_RIDERS` | `500` | No | Safe actor creation limit; must include 100-rider test |
| `EVAL_MAX_RESTAURANTS` | `100` | No | Evaluation fixture safety limit |
| `EVAL_MAX_CUSTOMERS` | `1000` | No | Evaluation fixture safety limit |
| `EVAL_TOKEN_EXPIRE_MINUTES` | `1440` | No | Lifetime of tokens returned by `/api/eval/actors` |
| `RATE_LIMIT_ENABLED` | `true` | No | Turns rate limiting on or off |
| `RATE_LIMIT_USER_PER_MINUTE` | `600` | No | Requests per authenticated user |
| `RATE_LIMIT_LOCATION_PER_MINUTE` | `120` | No | Location pings per rider |
| `RATE_LIMIT_SUPPORT_PER_MINUTE` | `30` | No | AI support questions per user |
| `RATE_LIMIT_PLACES_PER_MINUTE` | `60` | No | Address searches, for each account or visitor |
| `RATE_LIMIT_AUTH_PER_MINUTE` | `30` | No | Login and register attempts per IP |
| `DISPATCH_INITIAL_RADIUS_M` | `3000` | No | Initial candidate search radius |
| `DISPATCH_MAX_RADIUS_M` | `8000` | No | Maximum configured radius expansion |
| `DISPATCH_RADIUS_EXPANSION_FACTOR` | `1.5` | No | Radius expansion multiplier |
| `DISPATCH_OFFER_TIMEOUT_SECONDS` | `30` | No | Required offer response window |
| `DISPATCH_NO_CANDIDATE_RETRY_SECONDS` | `5` | No | Delay before the next search round when no rider is eligible |
| `DISPATCH_CANDIDATE_BATCH_SIZE` | `100` | No | Candidates fetched per GEO query |
| `DISPATCH_MAX_TASK_RETRIES` | `8` | No | Bounded infrastructure retry count |
| `DISPATCH_RETRY_BASE_SECONDS` | `1` | No | Backoff base for infrastructure retries |
| `DISPATCH_RETRY_MAX_SECONDS` | `60` | No | Backoff cap for infrastructure retries |
| `DISPATCH_BATCHING_ENABLED` | `true` | No | Offer a second order to a rider already collecting from the same place |
| `DISPATCH_BATCH_MAX_DETOUR_M` | `1000` | No | Extra distance the later customer's food may travel; twice this in a surge |
| `DISPATCH_SURGE_ENABLED` | `true` | No | Look further when an area has too few riders |
| `DISPATCH_SURGE_MIN_WAITING` | `5` | No | Orders that must be waiting nearby before a surge can start |
| `DISPATCH_SURGE_MAX_RADIUS_M` | `12000` | No | Maximum search radius during a surge |
| `RIDER_OFFLINE_SECONDS` | `60` | No | Required rider freshness threshold |
| `RIDER_LOCATION_SWEEP_INTERVAL_SECONDS` | `5` | No | Offline sweeper cadence |
| `RIDER_LOCATION_METADATA_TTL_SECONDS` | `300` | No | Retention for latest-location metadata; not online duration |
| `RIDER_LOCATION_MAX_ACCURACY_METERS` | `250` | No | Optional GPS quality threshold |
| `ETA_DEFAULT_SPEED_KMPH` | `20` | No | Initial ETA speed assumption |
| `ETA_ROAD_DISTANCE_MULTIPLIER` | `1.3` | No | Approximation factor for road distance |
| `ETA_PICKUP_HANDLING_MINUTES` | `3` | No | Handling time added before pickup |
| `ETA_MIN_MINUTES` | `1` | No | Lower bound on displayed ETA |
| `ETA_MAX_MINUTES` | `180` | No | Upper bound on displayed ETA |
| `ETA_MIN_RECALC_INTERVAL_SECONDS` | `0` | No | Optional ETA throttle; `0` recalculates on every ping |
| `ROUTING_URL` | `https://router.project-osrm.org` | No | An OSRM server for routes and turns along roads; `off` draws straight lines. It receives positions, never names. The default is a public demo server for light use |
| `GEOCODING_URL` | `https://photon.komoot.io` | No | A Photon server for address search, or `off`. It receives searched text and map points, never names. The default is a public server for light use |
| `SSE_HEARTBEAT_INTERVAL_SECONDS` | `15` | No | SSE keepalive interval |
| `SSE_CLIENT_BUFFER_MAX_EVENTS` | `100` | No | Per-client event buffer |
| `SSE_MAX_CONNECTIONS_PER_PROCESS` | `1000` | No | Initial guardrail to validate under load |
| `OUTBOX_POLL_INTERVAL_SECONDS` | `1` | No | Outbox publisher polling interval |
| `OUTBOX_BATCH_SIZE` | `100` | No | Maximum events claimed per batch |
| `LOG_LEVEL` | `INFO` | No | Structured log threshold |
| `METRICS_ENABLED` | `true` | No | Exposes internal metrics endpoint |
| `DELIVERY_MAX_DISTANCE_M` | `8000` | No | How far a restaurant delivers; farther ones are not listed and cannot be ordered from |
| `DELIVERY_FEE_BASE_MINOR` | `2500` | No | Delivery fee in paise, before tax |
| `DELIVERY_FEE_INCLUDED_M` | `2000` | No | Straight-line distance the base fee covers |
| `DELIVERY_FEE_PER_KM_MINOR` | `800` | No | Added for each kilometre started beyond that |
| `FOOD_TAX_PERCENT` | `5` | No | GST on food, after any discount |
| `DELIVERY_TAX_PERCENT` | `18` | No | GST on the delivery fee |
| `ORDER_PAYMENT_TIMEOUT_MINUTES` | `15` | No | An unpaid order is cancelled after this |
| `ORDER_ACCEPT_TIMEOUT_MINUTES` | `10` | No | A paid order the restaurant has not answered is cancelled after this |
| `ORDER_PREPARATION_GRACE_MINUTES` | `60` | No | How far past the promised time food may be before the order is cancelled |
| `ORDER_RIDER_SEARCH_TIMEOUT_MINUTES` | `45` | No | Ready food without a rider is cancelled after this |
| `AI_PROVIDER` | `mock` | No | `mock` (no AI, template answers), `gemini`, or `groq` |
| `AI_API_KEY` | Empty | Conditional | Provider key. Without one, answers come from the template |
| `AI_MODEL` | Empty | No | Model name; empty uses the provider's default |
| `AI_REQUEST_TIMEOUT_SECONDS` | `20` | No | Limit for one question, including every tool round |

The deployment's values must be validated against the exact settings model. If an environment variable is intentionally renamed in implementation, update this document, `.env.example`, Compose, and the README together.

### 7.3 Required evaluator settings

The evaluator deployment must explicitly set:

```env
APP_ENV=evaluation
ENABLE_EVAL_ENDPOINTS=true
PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test
DISPATCH_OFFER_TIMEOUT_SECONDS=30
JWT_SECRET_KEY=<openssl rand -hex 32>
RIDER_OFFLINE_SECONDS=60
```

The actor endpoint must create exactly the number of records requested or return a clear validation error when a configured safety limit is exceeded. It must not silently truncate the requested counts.

### 7.4 Secret handling

- `.env.example` contains placeholder values only, except the explicitly required evaluation webhook secret may be documented as the assignment test value.
- `.env` is ignored by Git.
- JWT secret must be different from the payment webhook secret.
- Never print secrets during startup or health checks.
- Rotate real secrets independently of application releases.
- Use a deployment secret manager for production; Compose environment variables are acceptable for local/evaluation use.

## 8. Docker build design

### 8.1 How the image is built

The `Dockerfile` has two stages. Node builds the web apps, then a Python image installs the locked packages and
copies the application, the migrations, and the built web files.

- It runs as a user without root rights.
- `.env`, `.git`, tests, documents, and caches are not copied (`.dockerignore`).
- The API, worker, scheduler, and migration job use this one image with different commands.

### 8.2 Image tagging

CI only checks that the image builds; it publishes nothing. A server builds its own image, `tomato-live:local`, from
the checked-out commit.

## 9. Docker Compose design

### 9.1 Compose services

The Compose file defines:

- `postgres` with a named data volume and readiness check.
- `redis` with persistence enabled for the local/evaluation deployment and readiness check.
- `migrate` as a one-shot Alembic process.
- `api` started after dependencies are healthy and migration succeeds.
- `worker` started after dependencies are healthy and migration succeeds.
- `scheduler` started after dependencies are healthy and migration succeeds.
- `mailpit`, a local inbox for emails.

### 9.2 Startup ordering

The required order is:

```text
PostgreSQL healthy ─┐
                    ├─> Alembic upgrade head ─> API / Worker / Scheduler
Redis healthy ──────┘
```

`depends_on` without health conditions is not a readiness guarantee. Application clients must also use connection retry/backoff during startup and recover from transient disconnects.

### 9.3 Compose files

| File | For |
|---|---|
| `docker-compose.yml` | The whole stack |
| `docker-compose.server.yml` | Added on a public server: Caddy, and no local inbox |
| `docker-compose.test.yml` | A separate PostgreSQL and Redis for the integration tests |

PostgreSQL and Redis are not published to the host.

### 9.4 Redis logical databases

Two Redis databases keep the keys apart:

- DB 0: location GEO/indexes, latest metadata, Pub/Sub data plane.
- DB 1: Celery broker.

Redis Pub/Sub channels are not scoped by logical database in the same way ordinary keys are, so channel names must remain namespaced (`tracking:rider:*`, `tracking:order:*`). Logical DB separation is not a security boundary and all roles still share one Redis server in this topology.

## 10. Local development workflow

### 10.1 Prerequisites

- Git.
- Docker Engine or Docker Desktop.
- Docker Compose v2.
- Python version matching the repository runtime for IDE/test execution outside containers.
- A terminal capable of running shell commands.

### 10.2 First-time setup

```bash
git clone <public-repository-url>
cd TomatoLive
cp .env.example .env
```

Edit `.env` for the local environment. Generate a unique local JWT secret. Keep the required evaluation webhook secret in the evaluation profile/configuration, not as a shared production secret.

Build and start the stack. Migrations run by themselves before the application starts:

```bash
docker compose up --build --wait
```

Verify:

```bash
docker compose ps
curl -fsS http://localhost:8000/health/live
curl -fsS http://localhost:8000/health/ready
```

OpenAPI docs:

```text
http://localhost:8000/docs
```

### 10.3 Useful commands

```bash
# Follow all application logs
docker compose logs -f api worker scheduler

# Follow a specific process
docker compose logs -f worker

# Show service state
docker compose ps

# Rebuild application image
docker compose build

# Apply latest schema migrations
docker compose run --rm migrate

# Stop containers but retain named volumes
docker compose down

# Stop and delete local database/Redis volumes (DESTRUCTIVE)
docker compose down -v

# Open a shell in API container
docker compose exec api sh

# Run the tests against their own PostgreSQL and Redis
docker compose -f docker-compose.test.yml up -d --wait
pytest -n 4 tests
```

`down -v` deletes the local database and Redis data.

## 11. Database migrations and schema lifecycle

### 11.1 Alembic as the migration tool

All schema changes must be represented by versioned Alembic migrations. Do not rely on `Base.metadata.create_all()` at application startup for the evaluation or production path.

Migration responsibilities:

- Create tables, constraints, indexes, and enum/check definitions.
- Add and remove columns in a controlled way.
- Preserve existing records during upgrades.
- Support a clean database upgrade from an empty database.
- Provide downgrade scripts when a safe downgrade is meaningful.

### 11.2 Migration naming

Use descriptive revisions, in this order:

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
  0013_waiting_orders.py
  0014_google_sign_in.py
  0015_gateway_payments.py
  0016_handover_codes_and_messages.py
  0017_batched_and_surge_offers.py
```

This sequence is owned by Document 02. Avoid one giant migration that is hard to review.

### 11.3 Migration execution policy

- Run migrations once as a release/one-shot job before starting new application processes.
- Do not let every API replica independently run `alembic upgrade head` at startup.
- A PostgreSQL advisory lock makes simultaneous migration jobs run one at a time.
- Back up production data before destructive or high-risk schema changes.
- Prefer expand/migrate/contract changes for future zero-downtime deployments.

### 11.4 Migration validation in CI

The integration tests start from an empty PostgreSQL database and build it with the migrations, so every test runs on
the migrated schema. `tests/integration/test_migrations.py` tests the migrations themselves.

### 11.5 Seed data

Evaluation actors are created through the fixed evaluation endpoint. Do not require a developer-only seed script to create hidden assumptions for the evaluator. The public test logins are created separately, by `python -m app.modules.auth.test_logins`, which is safe to repeat.

## 12. Health checks and operational endpoints

### 12.1 Liveness

`GET /health/live` answers whether the API process is alive and able to serve the health route.

- It must be lightweight.
- It should not perform expensive database scans.
- It should not expose secrets or stack traces.
- A successful liveness response does not prove PostgreSQL, Redis, or the worker is healthy.

### 12.2 Readiness

`GET /health/ready` checks whether the API can serve normal requests. It should verify essential dependencies with bounded timeouts:

- PostgreSQL connection succeeds.
- Redis connection succeeds.
- Application configuration has loaded.

Return a non-success status while a critical dependency is unavailable. The response should contain only safe status information, not connection strings or exception details.

The health checks of the worker and scheduler look for a heartbeat that a scheduled task renews every 10 seconds. A running Celery process does not prove the queue is draining, so queue lag and task metrics are in `/metrics` as well.

### 12.3 Metrics endpoint

Prometheus-format metrics are at `/metrics`. On a public server Caddy answers that path with 404, so only the server itself can read them.

Metric labels must be bounded. Do not label metrics with order IDs, rider IDs, customer IDs, email addresses, tokens, or arbitrary exception text.

### 12.4 Health endpoint security

Health routes must never expose:

- Environment variables.
- Secrets or tokens.
- Database credentials/DSNs.
- Raw dependency exception messages.
- Customer/rider location data.

## 13. CI pipeline

### 13.1 CI goals

Every push and pull request should run the same deterministic quality gates. The pipeline should catch syntax, style, typing, migration, contract, and correctness regressions before deployment.

### 13.2 What runs

`.github/workflows/ci.yml` runs two jobs in parallel on every push:

| Job | Steps |
|---|---|
| `test` | Install locked packages, Ruff lint, Ruff format check, mypy, unit tests, integration tests on real PostgreSQL and Redis |
| `image` | Build the Docker image |

### 13.3 Requirements for a change

- CI passes.
- Database schema changes include Alembic migrations.
- API changes update Document 06; dispatch changes update Document 04. Both come with integration tests.
- New settings update `app/config.py`, `.env.example`, and Section 7.2, which a unit test compares.
- No secret, local database file, or generated credential is committed.

## 14. Test environment architecture

### 14.1 Real infrastructure for correctness tests

Use actual PostgreSQL and Redis for integration tests. SQLite is not an acceptable substitute for tests involving:

- `SELECT ... FOR UPDATE` behaviour.
- Partial unique indexes.
- PostgreSQL check constraints.
- Transaction isolation and deadlocks.
- `SKIP LOCKED` behaviour.
- Concurrent updates to rider capacity.

`tests/unit` covers pure logic without PostgreSQL or Redis. `tests/integration` needs both.

### 14.2 Isolation between tests

- Use a dedicated test database, never the developer's default/local database.
- Use unique test data or transaction rollback for isolated unit/integration cases.
- Concurrency tests require independently committed sessions/connections; a single shared transaction does not prove a race is safe.
- Use a dedicated Redis DB/key prefix for tests and clean it after each test suite.
- Do not run destructive test cleanup against a non-test Redis URL.
- Keep clocks controllable for expiry/time-window unit tests; integration tests should additionally exercise database clock predicates.

### 14.3 Test fixtures

Common fixtures should create:

- Customer, restaurant, rider, and admin user identities.
- Restaurant profile and menu items.
- Rider profile with configurable capacity.
- Customer delivery coordinates.
- A valid order and payment state.
- Rider Redis location and last-seen entry.
- Dispatch session and pending offer when required.
- A signed webhook event with exact raw bytes.

Evaluation actor creation should reuse the same underlying fixture/service functions rather than having a separate, weaker path that creates incomplete records.

## 15. Testing layers and acceptance criteria

### 15.1 Unit tests

Test deterministic logic without relying on external infrastructure:

- Pydantic input validation and normalization.
- JWT claim parsing and role mapping.
- Order transition matrix.
- Payment state transition policy.
- Idempotency request hashing.
- Webhook signature parser and HMAC computation.
- Haversine distance and ETA rounding.
- Rider candidate filtering predicates.
- Delay reason classification rules.
- Error mapping to the common response envelope.

Unit tests are fast and should run on every commit.

### 15.2 Repository and integration tests

Test actual module behaviour against PostgreSQL and Redis:

- Create customer, restaurant, rider, and menu data.
- Create an order and verify price snapshots and idempotency record.
- Verify repeat order request returns the original order.
- Verify same key with a different body conflicts.
- Verify payment webhook creates one event/payment transition.
- Verify outbox record is committed with the business mutation.
- Verify Redis GEO coordinates are written in longitude/latitude order.
- Verify last-seen freshness and offline filtering.
- Verify authorized SSE snapshot and event delivery.
- Verify worker consumes dispatch messages and creates offers.

### 15.3 API contract tests

Run tests directly against FastAPI routes using the documented request/response contracts.

Evaluator-critical cases:

1. `POST /api/orders` requires `Idempotency-Key` and returns `id`, `status`, and `total`.
2. `POST /api/orders/{id}/status` enforces actor permissions and legal transitions.
3. `POST /api/riders/{id}/location` accepts the documented `lat` and `lng` request shape.
4. `GET /api/riders/{id}/offers` returns `{"offers": []}` when empty and returns objects containing exactly the required `offer_id` and `order_id` fields.
5. `POST /api/riders/{id}/offers/{offer_id}/accept` rejects late, foreign, or already-consumed offers.
6. `GET /api/orders/{id}` includes `id`, `status`, and `total`.
7. `GET /api/orders/{id}/track` returns `text/event-stream` for an authorized order.
8. `POST /api/payments/webhook` verifies the exact raw-body HMAC format and secret.
9. `POST /api/eval/actors` uses the exact request and response shape when enabled.
10. `/docs` and `/openapi.json` are accessible.

Contract tests must assert the exact required field names and data shapes, not only HTTP success codes.

### 15.4 Concurrency tests

The following cases must run using separate PostgreSQL sessions/connections and coordinated concurrent tasks. Use barriers/events to make races reproducible rather than depending on random timing.

| Scenario | Execution | Required invariant |
|---|---|---|
| Same order, competing riders | Two riders accept different offers for one order at the same time | Exactly one active assignment |
| Same rider, final capacity slot | Two READY orders target one rider with one free slot | At most one new assignment succeeds |
| Offer accept versus expiry | Acceptance transaction races expiry sweeper | Offer has exactly one terminal state |
| Duplicate dispatch delivery | Two workers consume the same READY event | At most one pending offer/session progression |
| Same idempotency key | Concurrent create-order requests with identical key/body | One order and one idempotency result |
| Idempotency payload conflict | Same key is submitted with different content | One request wins; other gets deterministic conflict |
| Duplicate webhook | Same event ID received concurrently | One payment mutation and one set of side effects |
| Duplicate delivery transition | Two completion requests race | One terminal transition and one capacity decrement |
| Cancellation versus acceptance | Order cancellation races rider offer acceptance | No assignment remains active for an order that committed cancellation first; outcome follows serialization order |
| Outbox publication retry | Publisher crashes after broker enqueue but before marking published | Duplicate message creates no duplicate business effect |
| Capacity reconciliation | Counter is deliberately corrupted in a fixture | Reconciliation detects mismatch and does not silently rewrite history |

For every run, query PostgreSQL after completion and assert:

```text
COUNT(active assignments per order) <= 1
0 <= riders.active_order_count <= riders.capacity
riders.active_order_count = COUNT(active assignments for that rider)
No ACCEPTED offer has expires_at <= accepted_at
No EXPIRED offer has a successful assignment caused by that offer
```

The assignment-history model may retain cancelled/completed rows; the invariant applies to the active assignment subset.

### 15.5 Location and tracking tests

- Valid GPS ping updates GEO, last-seen, and latest metadata together.
- Invalid coordinates do not modify any Redis structures.
- A stale/out-of-order ping cannot overwrite a newer accepted sample.
- A rider older than 60 seconds is excluded even if the offline sweeper has not run.
- A fresh ping racing offline cleanup remains indexed after the race.
- An offline rider with an active assignment keeps the assignment and capacity count; only location freshness changes.
- Customer SSE receives a snapshot, location update, status update, and ETA update.
- SSE disconnect removes local subscriptions and resources.
- Reconnect creates a new authorized snapshot.
- Slow SSE clients cannot cause unbounded per-client memory growth.
- Redis Pub/Sub reconnect behaviour is explicit; missed transient GPS events are not represented as replayed history.

### 15.6 Payment tests

- Valid test signature over exact raw body succeeds.
- A different raw body with the old signature fails.
- Invalid or missing `t`/`v1` fields fail.
- Signature comparison uses constant-time comparison.
- Timestamp outside configured tolerance fails.
- Replayed event ID is acknowledged without a second business mutation.
- Same event ID with a different payload is logged/flagged as a conflict, not treated as a new payment.
- Unknown order, wrong amount, and unsupported event type are rejected safely.
- A successful payment event does not automatically move the order to `ACCEPTED`.
- Payment processing and event deduplication commit atomically.

### 15.7 AI support tests

Use a deterministic fake tool provider for most CI cases. Use a live LLM smoke test only when credentials and cost controls are explicitly enabled.

Tests must verify:

- The support service calls order tools rather than inventing status.
- Tool results are scoped to the authenticated customer/admin.
- Missing order data produces an explicit unavailable response.
- Tool timeout/provider outage produces a controlled error/fallback.
- A tool result for a different customer is never exposed.
- Delay classification includes evidence references/fields and supports `UNKNOWN`.
- The model cannot invoke arbitrary SQL, arbitrary HTTP requests, or tools outside the allowlist.

### 15.8 End-to-end tests

A complete happy-path test should execute:

```text
Create evaluation actors
  -> Create order with Idempotency-Key
  -> Receive signed payment.succeeded webhook
  -> Restaurant accepts order
  -> Restaurant marks order READY
  -> Outbox publisher enqueues dispatch work
  -> Worker discovers nearby rider
  -> Rider receives offer
  -> Rider accepts within 30 seconds
  -> Assignment is committed
  -> Rider marks order PICKED_UP
  -> Customer opens SSE tracking
  -> Rider location update reaches customer
  -> Rider marks order DELIVERED
  -> Rider capacity is released
```

Also implement negative-path end-to-end scenarios: forged webhook, late accept, no available rider, rider goes offline, customer is unauthorized, and duplicate requests.

## 16. Required simulator design

### 16.1 Purpose

The simulator validates the integrated dispatch and location pipeline without requiring a frontend. It must support the assignment's good-to-have scenario of 200 orders and 100 moving riders, and the evaluator's dispatch scenario of 300 orders in two minutes with 100 riders.

### 16.2 What it does

`scripts/simulator.py` uses the public API only, as an outside tester would. It creates its people
with `/api/eval/actors`, then plays the whole lifecycle:

- Customers send every order twice at once with one `Idempotency-Key`. Some follow the live stream.
- Every payment event is signed over the exact bytes sent, and delivered twice. One order in ten also
  gets a forged one.
- Restaurants accept each order and mark it ready.
- Riders ping every five seconds, ask for offers every second, ride in a straight line to the
  restaurant and the customer, and report both. They go at 250 km/h by default so that a run is short.

### 16.3 Running it

```bash
python scripts/simulator.py --base-url http://localhost:8000
python scripts/simulator.py --base-url http://localhost:8000 --profile stress --json report.json
```

| Profile | Shape | What it tests |
|---|---|---|
| `mixed` (default) | 200 orders, 100 riders. Riders let 1 offer in 10 expire, and 5 riders vanish halfway | Reassignment and recovery |
| `stress` | 300 orders in 2 minutes, 100 riders, every accept sent twice at once | The evaluators' dispatch load |
| `one-account` | As `stress`, through one customer and one restaurant, with every order read once a second | Rate limits against a concentrated harness |

`--help` lists every setting, such as `--riders`, `--capacity`, `--ignore`, `--speed`, and `--seed`. The
seed fixes positions and decisions; timing still varies with the machine.

### 16.4 The verdict

The script exits with 1, and says why, if any of these happened:

- an order was assigned to two riders, or names a rider who did not win it;
- a rider held more orders than their capacity;
- an order was lost, or not delivered within `--seconds` plus `--grace`;
- one idempotency key made two orders, a forged payment was accepted, or a repeated one was not
  recognised;
- a tracking stream lacked a snapshot, status, location, or ETA;
- the rate limit refused a request, or the server answered with a 5xx.

The report has counts and p50, p95, p99, and maximum times, all measured from the client. Offers are
seen by asking once a second, so "ready to first offer" includes up to a second of waiting to ask.

### 16.5 Safety

- It works only where `ENABLE_EVAL_ENDPOINTS=true`, which production refuses.
- It leaves its accounts and orders behind, so use a separate database if yours matters.
- Tokens stay in memory. Tokens and secrets are never printed. No real money is involved.

## 17. Load and performance test plan

### 17.1 Workload reference points

The design uses these reference workloads:

- Business context: 50,000 orders per day in one city.
- Required good-to-have simulator: 200 orders and 100 moving riders.
- Evaluation concurrency: 100 riders and 300 orders in two minutes.
- Rider ping interval: every five seconds.

50,000 daily orders is an average volume indicator, not a peak load target. The evaluation burst and simulator are more useful for initial acceptance tests.

### 17.2 What is measured

Load is tested with the simulator's profiles (Section 16.3). It reports request times, the times from ready to offered
and from ready to assigned, and the time for a rider's ping to reach the customer.

### 17.3 Criteria and results

These must hold in every run:

- Zero double assignments.
- Zero rider capacity violations.
- Zero expired offers accepted.
- Zero duplicate payment mutations for the same provider event ID.
- No illegal order state transitions.

The brief asks for riders within seconds but gives no exact limit. Measured results are in the README: with 300 orders
in two minutes, 95 of 100 orders had a rider within 1.6 seconds on a laptop and 1.9 seconds on the live server. A rider
who ignores an offer adds up to 30 seconds, which the server cannot shorten.

### 17.4 Capacity

- Each API process may use `DATABASE_POOL_SIZE + DATABASE_MAX_OVERFLOW` = 20 connections; PostgreSQL allows 200 in all.
- More worker concurrency can increase lock contention without assigning riders faster.
- A test on one server says nothing about running on several.

## 18. Observability design

### 18.1 Structured logs

Emit JSON structured logs to stdout/stderr so Docker captures them. Fields:

- `timestamp` in UTC ISO 8601.
- `level`.
- `service` (`api`, `worker`, `scheduler`, `migrate`).
- `event`, a fixed name, and `logger`.
- `request_id` in the API, `task_id` in the worker.
- IDs such as `order_id`, `rider_id`, and `offer_id` where relevant.
- `duration_ms` where relevant.
- `outcome`, `reason`, or `code` where relevant.

Do not log raw JWTs, passwords, payment signatures, webhook secrets, API keys, or full customer delivery addresses. Do not include raw GPS coordinates in normal operational logs.

### 18.2 Events in logs

| Area | Events |
|---|---|
| Requests | `http.request`, `http.unhandled_error`, `dependency.unavailable`, `rate_limit.unavailable` |
| Events and jobs | `outbox.published`, `outbox.event_failed`, `dispatch.job_finished` |
| Dispatch | `dispatch.offer_created`, `dispatch.offer_accepted`, `dispatch.offer_expired`, `dispatch.no_candidate`, `dispatch.assignment_conflict`, `dispatch.invariant_violated` |
| Orders | `orders.timed_out` |
| Riders and tracking | `rider.offline_detected`, `rider.location_failed`, `tracking.pubsub_disconnected`, `tracking.stream_failed` |
| Payments | `payments.amount_mismatch`, `payments.confirmation_delayed`, `payments.refund_delayed`, `payments.check_failed`, `operations.refund_failed` |
| Security | `security.webhook_event_conflict`, `security.payment_signature_invalid` |
| AI support | `support.provider_failed`, `support.fallback` |

Status changes are not logged as events; each is a row in `order_events`.

### 18.3 Metrics

Use Prometheus-compatible counters, gauges, and histograms. The metrics are:

| Metric | Type | Primary purpose |
|---|---|---|
| `http_requests_total` | Counter | API request volume and result by route template/status |
| `http_request_duration_seconds` | Histogram | API latency |
| `dispatch_assignment_latency_seconds` | Histogram | READY-to-assignment latency |
| `dispatch_assignment_conflict_total` | Counter | Concurrency conflict outcomes |
| `rider_location_updates_total` | Counter | Accepted location writes |
| `rider_location_rejections_total` | Counter | Pings for another rider, out of order, or while Redis is down |
| `riders_online_current` | Gauge | Freshly indexed rider count |
| `tracking_sse_connections_active` | Gauge | Open tracking streams |
| `tracking_events_dropped_total` | Counter | Realtime backpressure drops |
| `tracking_sse_disconnects_total` | Counter | Closed streams by reason |
| `tracking_pubsub_reconnects_total` | Counter | Lost Pub/Sub connections |
| `outbox_pending_events` | Gauge | Pending publication backlog |
| `outbox_failing_events` | Gauge | Pending events that have failed at least once |
| `outbox_oldest_pending_seconds` | Gauge | Age of the oldest unpublished event |
| `celery_queue_depth` | Gauge | Messages waiting in each queue |
| `rider_location_write_duration_seconds` | Histogram | Time to store one ping |
| `support_answers_total` | Counter | Support answers by the AI and by the template |
| `ai_provider_requests_total` | Counter | Calls to the AI provider by outcome |
| `app_info` | Gauge | Which service and environment is running |

Backlog and online-rider gauges are measured by the API when `/metrics` is scraped, because worker processes expose no metrics endpoint. They read `NaN` when PostgreSQL or Redis cannot be reached. Worker outcomes are logged instead: `dispatch.offer_created`, `dispatch.offer_expired`, `dispatch.no_candidate`, `dispatch.job_finished`, and `dispatch.invariant_violated`.

Use only bounded labels such as route template, HTTP status code, event type, and fixed reason codes. Do not use IDs or arbitrary exception messages as metric labels.

### 18.4 Tracing

There is no distributed tracing. A request's log lines share its `request_id`, and a job's share its `task_id`.

### 18.5 Dashboards

No metrics dashboard is included. The staff page at `/ops` shows orders by status, riders online, capacity, expired
offers, and restaurants short of riders. The rest is in `/metrics`.

## 19. Alerting and runbooks

No alerts are configured. These are the conditions to watch for, and what to do first.

| Condition | Where it shows | Initial response |
|---|---|---|
| Database unavailable | Readiness/database health fails | Check PostgreSQL container/service, disk, connection count, and credentials |
| Redis unavailable | Redis health fails or API Redis errors rise | Check Redis process/memory/persistence; do not dispatch using stale cached locations |
| Dispatch backlog | Oldest READY order or queue wait exceeds target | Check worker health, queue depth, DB locks, and candidate availability |
| Outbox backlog | Oldest unpublished event exceeds threshold | Check publisher task, broker health, and failed event logs |
| Rider supply shortage | Many `dispatch.no_candidate` log events, or a surge on `/ops` | Check rider ping freshness, online count, radius, and capacity |
| Offer expiry spike | Many `dispatch.offer_expired` log events, or the count on `/ops` | Check offer delivery/polling, rider availability, and expiry scheduler |
| Capacity invariant mismatch | `dispatch.invariant_violated` in the log | Stop automatic repair; inspect assignment history and transaction logs |
| Webhook invalid spike | `401` answers for the webhook in `http_requests_total` | Check provider/test signing, secret configuration, raw-body middleware, and possible abuse |
| SSE drop spike | Realtime event drops/reconnects rise | Check Redis Pub/Sub, subscriber cleanup, event buffers, and API resource use |
| LLM provider outage | Support tool/provider failures rise | Keep order/dispatch APIs working; use controlled support fallback |

### 19.1 Runbook: dispatch backlog

1. Check `READY` orders with no active assignment and no unexpired pending offer.
2. Check Celery worker container state and logs.
3. Check Redis broker connectivity and queue depth.
4. Check PostgreSQL connections, lock waits, deadlocks, and slow transactions.
5. Check fresh online rider count and capacity utilization.
6. Inspect the relevant dispatch session and offer history.
7. The recovery task runs every second by itself. Check that `scheduler` and `worker` are healthy.
8. Do not add `rider_assignments` rows by hand or change `active_order_count`.

### 19.2 Runbook: outbox backlog

1. Inspect pending event count and oldest pending age.
2. Verify publisher task is running.
3. Verify Redis broker availability.
4. Inspect failed event attempts and error categories.
5. Leases of a stopped publisher expire after 60 seconds and are taken over automatically.
6. Republish with idempotent consumers.
7. Verify the corresponding domain state is already committed before replaying an event.

### 19.3 Runbook: rider location appears stale

1. Confirm the rider is still sending pings.
2. Check API location endpoint errors and Redis write latency.
3. Inspect `riders:last_seen` score using consistent epoch milliseconds.
4. Confirm candidate filtering enforces the 60-second threshold even if the sweeper is delayed.
5. Check that a Lua write/cleanup race has not removed a fresh GEO update.
6. Do not manually mark the rider online without a valid fresh ping.

### 19.4 Runbook: payment webhook rejected

1. Confirm the configured webhook secret is the intended environment's secret.
2. Check timestamp tolerance and system clock synchronisation.
3. Confirm signature is calculated over exact raw request bytes.
4. Confirm header parsing preserves `t` and `v1` values.
5. Check the signed payload and expected event ID in secure test tooling; never print secrets.
6. Do not manually mark a payment SUCCEEDED merely to unblock an order.

### 19.5 Runbook: rider capacity mismatch

1. Stop/disable new dispatch acceptance for the affected rider if the counter may permit over-assignment.
2. Query active `rider_assignments` and compare them with `riders.active_order_count`.
3. Check recent assignment, delivery, and cancellation transactions.
4. Identify whether the issue is a missing assignment row, duplicate release, manual edit, or a transaction bug.
5. Correct the state through a controlled audited repair transaction.
6. Re-run concurrency and reconciliation tests before restoring normal dispatch.

## 20. Failure and recovery procedures

### 20.1 API process restart

- API is stateless with respect to durable business data.
- Client retries use idempotency keys where required.
- SSE clients reconnect and obtain a fresh snapshot.
- Redis Pub/Sub events missed during disconnect are not replayed; snapshots restore current view.

### 20.2 Worker crash/restart

- Celery redelivers eligible unacknowledged tasks according to configured acknowledgement/retry behaviour.
- Tasks re-read PostgreSQL state before performing a business transition.
- Task side effects are idempotent.
- A periodic recovery sweeper identifies READY orders or offers that require processing.
- Retry counts are bounded and terminal failures are logged/visible for operator intervention.

### 20.3 Redis outage/restart

- Location writes return a retryable failure if Redis does not confirm the atomic update.
- New dispatch candidate discovery is paused or fails closed when current location data cannot be trusted.
- No assignment may be made solely from stale in-memory candidate data.
- Riders become eligible again only after a fresh ping repopulates GEO and last-seen data.
- Broker outage delays asynchronous jobs; the outbox remains in PostgreSQL for later publication.
- Pub/Sub outage may interrupt live updates; clients reconnect and receive fresh snapshots.

### 20.4 PostgreSQL outage

- Order, payment, assignment, and capacity mutations fail safely.
- Do not return success when a required transaction has not committed.
- Dispatch workers retry transient connection failures with bounded exponential backoff and jitter.
- Do not fall back to Redis as the authority for order or assignment state.

### 20.5 LLM provider outage

- Order APIs, payment processing, dispatch, and tracking remain functional.
- AI support answers from order data using a fixed template (Document 06, Section 16.7).
- Do not invent status or delay reasons from cached prompts.
- Provider timeouts and tool failures are observable.

## 21. Backups, restore, and data retention

### 21.1 PostgreSQL

For local/evaluation use, named volumes preserve state across ordinary container restarts. This is not a backup.

On a public server `deploy/setup.sh` schedules `deploy/backup.sh` every night. It keeps the last 14 dumps in `backups/`,
on the same server and not encrypted. The restore command is at the top of the script. Copies elsewhere, encryption,
and point-in-time recovery are not set up.

### 21.2 Redis

Redis is not authoritative for orders or assignments. AOF persistence is useful for local/evaluation resilience, but the application must tolerate location index loss and rebuild from fresh pings. Celery jobs may be redelivered; consumers must remain idempotent.

Do not treat a Redis snapshot as the sole record of payment, assignment, or order state.

### 21.3 Data retention

- Preserve order, payment, offer, assignment, and audit history according to an explicit retention policy.
- Keep latest rider location metadata only for the configured short window.
- Do not persist detailed GPS history in v1.
- Avoid storing full webhook secrets/signatures after verification unless a carefully controlled audit requirement exists; store hashes and safe metadata instead.
- Restrict access to logs containing customer, rider, and payment identifiers.

### 21.4 Restore verification

A restore test should:

1. Restore a backup into an isolated environment.
2. Run schema migration checks.
3. Verify order/payment/assignment referential integrity.
4. Run rider capacity reconciliation.
5. Confirm application readiness.
6. Confirm Redis can be rebuilt from fresh location pings and PostgreSQL remains authoritative.

## 22. Deployment and release procedure

### 22.1 Evaluation deployment

On a new Ubuntu server, with a web address that already points to it:

```bash
git clone https://github.com/zeeshan770212/TomatoLive.git && cd TomatoLive
sudo deploy/setup.sh your-name.duckdns.org
```

The script installs Docker, creates the secrets, builds the image, runs the migrations, creates the test logins,
schedules backups, and waits until the address answers over HTTPS. To update, run `git pull` and the script again.

### 22.2 Public hosting for evaluation

The evaluators test a live deployment, so a local Compose stack is not enough. The same Compose stack runs on one virtual machine behind Caddy, which provides HTTPS. With 8 vCPUs it met the evaluators' load; with 2 it was correct but slow (see the README).

The host must support:

- long-running worker and scheduler processes that never sleep when idle, or offers will not expire;
- streaming responses without buffering or a short timeout, or SSE tracking will break;
- persistent PostgreSQL storage;
- public HTTPS access to the API only, with PostgreSQL and Redis kept private.

Required settings are in Section 7.3. After deploying, run the smoke test and the 300-order simulator against the public URL, because local results do not show proxy or network problems.

### 22.3 Production-like deployment (future)

A production deployment should replace Compose-managed stateful services with managed PostgreSQL and Redis, put a load balancer in front of several API servers, use a secret manager, store backups elsewhere, and independently scale API and worker capacity. Database migrations remain a single release step.

Do not claim that the local Compose topology provides high availability, automatic failover, or multi-zone durability.

## 23. Decisions and trade-offs

| Decision | Choice | Rationale | Trade-off |
|---|---|---|---|
| Deployment packaging | One image, multiple process commands | Simple codebase and independent process roles | Shared release unit; process scaling remains separate |
| Local orchestration | Docker Compose | Easy evaluator setup | Not high availability |
| Queue | Celery + Redis | Familiar task/retry model; small deployment footprint | At-least-once delivery; tasks must be idempotent |
| Database migrations | Alembic one-shot release job | Controlled schema evolution | Requires release ordering discipline |
| Correctness tests | PostgreSQL integration/concurrency tests | Matches locking/index semantics | Slower than mocked/SQLite tests |
| Realtime event transport | Redis Pub/Sub + SSE | Simple fan-out for transient updates | Events are not durable; reconnect uses snapshot |
| Metrics | Prometheus-compatible endpoint | Standard operational visibility | Must protect endpoint and control label cardinality |
| AI CI testing | Fake deterministic tool provider | Reproducible and low cost | Live provider behaviour needs separate smoke test |

**End of Document 07 — Deployment, Testing & Operations Design.**
