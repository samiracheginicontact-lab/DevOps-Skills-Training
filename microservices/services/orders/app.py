import json
import logging
import os
import secrets
import threading
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx
import pika
import psycopg
from fastapi import FastAPI, Header, HTTPException, Query
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("orders")
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://shop:classroom-db@localhost/shop")
RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://shop:classroom-mq@localhost:5672/%2F")
CATALOG_URL = os.environ.get("CATALOG_URL", "http://localhost:8001")
INTERNAL_TOKEN = os.environ.get("INTERNAL_TOKEN", "classroom-worker-token")


def database():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=3)


def initialize_database():
    with database() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id UUID PRIMARY KEY,
                items JSONB NOT NULL,
                total_cents INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                completed_at TIMESTAMPTZ
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS outbox (
                order_id UUID PRIMARY KEY REFERENCES orders(id),
                published BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)


def publish_pending():
    # Lock one outbox row until publish confirmation + commit. Other replicas
    # skip the locked row. A crash after publish can still produce a duplicate.
    with database() as conn:
        row = conn.execute("SELECT order_id FROM outbox WHERE NOT published FOR UPDATE SKIP LOCKED LIMIT 1").fetchone()
        if not row:
            return False
        params = pika.URLParameters(RABBITMQ_URL)
        params.socket_timeout = 3
        params.stack_timeout = 5
        params.blocked_connection_timeout = 5
        connection = pika.BlockingConnection(params)
        try:
            channel = connection.channel()
            channel.queue_declare(queue="orders", durable=True)
            channel.confirm_delivery()
            channel.basic_publish(
                exchange="", routing_key="orders", mandatory=True,
                body=json.dumps({"order_id": str(row["order_id"])}),
                properties=pika.BasicProperties(delivery_mode=2, content_type="application/json"),
            )
            conn.execute("UPDATE outbox SET published = TRUE WHERE order_id = %s", (row["order_id"],))
            log.info("event=order_published order_id=%s", row["order_id"])
        finally:
            connection.close()
    return True


def publisher(stop):
    while not stop.is_set():
        try:
            if not publish_pending():
                stop.wait(1)
        except Exception:
            log.exception("event=publish_retry")
            stop.wait(3)


@asynccontextmanager
async def lifespan(app):
    initialize_database()
    stop = threading.Event()
    thread = threading.Thread(target=publisher, args=(stop,), daemon=True)
    thread.start()
    yield
    stop.set()
    thread.join(timeout=10)


app = FastAPI(title="Mini Shop · Orders", lifespan=lifespan)


class OrderItem(BaseModel):
    product_id: str = Field(min_length=1, max_length=80)
    quantity: int = Field(ge=1, le=20, strict=True)


class NewOrder(BaseModel):
    items: list[OrderItem] = Field(min_length=1, max_length=6)


def price_items(items, catalog):
    products = {p["id"]: p for p in catalog}
    result = []
    seen = set()
    for item in items:
        if item.product_id in seen:
            raise HTTPException(422, "Combine quantities for duplicate products")
        seen.add(item.product_id)
        product = products.get(item.product_id)
        if not product:
            raise HTTPException(422, f"Unknown product: {item.product_id}")
        result.append({"product_id": item.product_id, "name": product["name"],
                       "quantity": item.quantity, "price_cents": product["price_cents"]})
    return result, sum(i["quantity"] * i["price_cents"] for i in result)


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with database() as conn:
            conn.execute("SELECT 1")
    except psycopg.Error:
        raise HTTPException(503, "Database unavailable")
    # RabbitMQ may be down: orders are safely buffered in the outbox.
    return {"status": "ok"}


@app.post("/orders", status_code=201)
def create_order(body: NewOrder):
    try:
        response = httpx.get(f"{CATALOG_URL}/products", timeout=3)
        response.raise_for_status()
    except httpx.HTTPError:
        raise HTTPException(503, "Catalog unavailable; please try again")
    items, total = price_items(body.items, response.json())
    order_id = uuid4()
    with database() as conn:
        row = conn.execute(
            "INSERT INTO orders (id, items, total_cents) VALUES (%s, %s, %s) RETURNING *",
            (order_id, Jsonb(items), total),
        ).fetchone()
        conn.execute("INSERT INTO outbox (order_id) VALUES (%s)", (order_id,))
    log.info("event=order_created order_id=%s total_cents=%s", order_id, total)
    return row


@app.get("/orders")
def list_orders(limit: int = Query(default=50, ge=1, le=100)):
    with database() as conn:
        return conn.execute("SELECT * FROM orders ORDER BY created_at DESC LIMIT %s", (limit,)).fetchall()


@app.get("/orders/{order_id}")
def get_order(order_id: UUID):
    with database() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = %s", (order_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Order not found")
    return row


@app.post("/internal/orders/{order_id}/complete")
def complete_order(order_id: UUID, x_internal_token: str = Header(default="")):
    if not secrets.compare_digest(x_internal_token, INTERNAL_TOKEN):
        raise HTTPException(403, "Invalid worker token")
    with database() as conn:
        # Repeated delivery preserves the original completion timestamp.
        row = conn.execute("""
            UPDATE orders SET status = 'completed', completed_at = COALESCE(completed_at, now())
            WHERE id = %s RETURNING *
        """, (order_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Order not found")
    log.info("event=order_completed order_id=%s", order_id)
    return row
