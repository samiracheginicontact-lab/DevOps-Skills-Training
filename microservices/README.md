# Little Shop

A small Python microservices application for a hands-on DevOps course. Browse six products, place an order, and watch a RabbitMQ worker fulfill it. No accounts, payments, stock management, or frontend build tooling.

## Run locally

Install Docker Desktop with Linux containers and Docker Compose v2, and make sure its engine is running. From this directory:

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose ps
```

- Shop: http://localhost:8080
- RabbitMQ management: http://localhost:15672 (user `shop`, password `classroom-mq` unless changed in `.env`)

Initial startup takes longer while images are downloaded and built. The Compose file waits for dependencies to become healthy. Refresh the browser after the frontend starts.

Place one or more products in the basket and select **Place order**. Orders start as **Pending** and become **Completed** after about five seconds. The UI polls every two seconds and shows the latest 50 orders, shared across everyone using this instance. Basket contents are local to the current page and reset on reload. Amounts are demo USD values stored as integer cents.

```powershell
docker compose logs -f orders worker
python scripts/smoke_test.py
```

The smoke test creates a real order and checks its price and eventual completion. Run it with the worker running and the queue mostly empty. It times out after 90 seconds.

## Architecture

```mermaid
flowchart LR
    Browser[Browser] --> Frontend[Frontend / Nginx :8080]
    Frontend --> Catalog[Catalog / FastAPI]
    Frontend --> Orders[Orders / FastAPI]
    Orders --> Catalog
    Orders --> DB[(PostgreSQL)]
    Orders -->|Outbox publisher| Rabbit[RabbitMQ / orders queue]
    Rabbit --> Worker[Python fulfillment worker]
    Worker -->|HTTP completion callback| Orders
```

| Component | Source | Responsibility |
| --- | --- | --- |
| Catalog | `services/catalog` | Fixed six-product catalog, served through FastAPI |
| Orders | `services/orders` | Validate products, calculate prices, own order data, publish work |
| Worker | `services/worker` | Consume one order at a time, simulate fulfillment, report completion |
| Frontend | `frontend` | Plain HTML/CSS/JavaScript served by Nginx; same-origin API proxy |
| PostgreSQL | Compose image | Persist orders and unpublished outbox entries |
| RabbitMQ | Compose image | Persist queued work; management UI for demonstrations |

Only the order service accesses the database. The worker talks to the order service over HTTP. Each Python service has its own Dockerfile and requirements for later independent CI builds. PostgreSQL schema creation happens on order-service startup; this starter does not yet include schema migrations.

## Message delivery

An order and its outbox entry are saved in one database transaction. A background publisher reads unpublished entries, sends persistent messages to a durable queue, waits for RabbitMQ publisher confirmation, then marks each entry published. During a RabbitMQ outage, new orders remain pending in PostgreSQL and are dispatched after recovery.

The worker uses manual acknowledgements and prefetch 1. It acknowledges a job only after the completion callback succeeds. Interrupted or failed jobs can be delivered again; the completion endpoint preserves the original completion timestamp. Delivery is **at least once**. Simulated processing can run more than once, so real fulfillment side effects would require their own idempotency design.

Malformed messages are rejected without requeue and discarded. Completion failures are retried indefinitely with a short delay, including permanent HTTP errors; a dead-letter queue and bounded retries are intentionally future lab work. This worker performs simulated processing only.

References: [RabbitMQ acknowledgement and publisher confirmation](https://www.rabbitmq.com/docs/confirms), [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/).

## API

Through the frontend proxy:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/catalog/products` | All products |
| GET | `/api/catalog/products/{id}` | One product |
| POST | `/api/orders` | Create an order |
| GET | `/api/orders?limit=50` | Latest orders (maximum 100) |
| GET | `/api/orders/{id}` | One order |

Example order body:

```json
{"items": [{"product_id": "mug", "quantity": 2}]}
```

Prices come from the catalog, never from the browser. Quantity must be an integer from 1 to 20; duplicate products and unknown product IDs are rejected.

Internal endpoints, reachable inside the Compose network:

- Catalog and orders: `GET /health/live`, `GET /health/ready`, interactive docs at `/docs`.
- Orders: `POST /internal/orders/{id}/complete`, with the `X-Internal-Token` header.

The internal callback is not routed by Nginx. Order readiness requires PostgreSQL; RabbitMQ is not required because the outbox buffers orders. The worker is a background process without an HTTP endpoint.

## First operational demonstrations

### Worker outage and backlog

```powershell
docker compose stop worker
```

Place several orders. Watch them remain pending and inspect the `orders` queue in RabbitMQ management. Restore processing:

```powershell
docker compose start worker
```

### Scale consumers

For a visible backlog, stop the worker and submit several orders first. Then:

```powershell
docker compose up -d --scale worker=3 worker
```

Watch several orders complete in parallel. Each worker handles one message at a time. Return to one replica with `docker compose up -d --scale worker=1 worker`.

### Broker outage and recovery

```powershell
docker compose stop rabbitmq
```

Place an order. It is saved as pending, while the publisher logs retries. Restore the broker and watch the outbox drain:

```powershell
docker compose start rabbitmq
```

### Slow processing

Set `PROCESSING_SECONDS=15` in `.env`, then recreate the worker:

```powershell
docker compose up -d worker
```

Change it back to `5` afterward. The supported delay is 0–300 seconds.

## Development checks

Python 3.12 is the container runtime. To run tests locally on Windows:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
docker compose config --quiet
```

Unit tests cover catalog behavior, order pricing and input validation, catalog outages, callback authorization, and worker acknowledgement/requeue decisions. The real database, broker, container build, and eventual order completion are checked by the separate smoke test against the running stack.

An additional optional database test checks real PostgreSQL persistence, rollback after a simulated broker failure, successful outbox dispatch, and idempotent completion. Set `TEST_DATABASE_URL` to an isolated test database before running pytest. It creates the schema and removes its own order afterward; the broker is mocked in this test. The complete-stack smoke test is still needed to verify RabbitMQ itself.

## Configuration and scope

`.env.example` contains local classroom defaults. Credentials substituted into connection URLs must be URL-safe (letters, digits, hyphens, and underscores are safe); more advanced secret handling can be added during deployment labs. Database and RabbitMQ data persist in named volumes. Changing default passwords after first boot does not update credentials already stored in those volumes.

The shop and RabbitMQ management ports bind to localhost. This starter has no user authentication or TLS and is intended for local teaching. Before using a shared deployment, add appropriate access controls and secret management.

GitLab CI, Kubernetes manifests, Argo CD, Prometheus/Grafana, and ELK are the next course stages; they are not included in this initial application.

## Stop

```powershell
docker compose down
```

This preserves orders and broker data. To intentionally reset the classroom, `docker compose down -v` deletes both data volumes.
