# Tomato Live

Backend for single-city food delivery: orders, payments, rider dispatch, and live tracking.

**Status:** Phase A (foundation) only. The app has configuration, the database schema, error
handling, logging, metrics, and health checks. The order, payment, dispatch, tracking, and
support endpoints are not built yet. The plan is in
[Document 09](docs/09-implementation-plan-and-progress-tracker.md).

## Run it

Needs Docker with Compose v2.

```bash
cp .env.example .env
docker compose up --build --wait
```

| URL | Purpose |
|---|---|
| <http://localhost:8000/docs> | OpenAPI documentation |
| <http://localhost:8000/health/live> | The process is running |
| <http://localhost:8000/health/ready> | PostgreSQL and Redis are reachable |
| <http://localhost:8000/metrics> | Prometheus metrics |

One image runs four processes: `api`, `worker`, `scheduler`, and a one-shot `migrate` that
finishes before the others start. PostgreSQL and Redis are not published to the host.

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
.venv/bin/pytest tests/integration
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
| `app/infrastructure/` | Transactions, ordered row locks, Redis client and key names |
| `app/workers/` | Celery app and tasks |
| `migrations/` | Alembic migrations, the only thing that creates tables |
| `docs/` | Design documents; start with [docs/README.md](docs/README.md) |
