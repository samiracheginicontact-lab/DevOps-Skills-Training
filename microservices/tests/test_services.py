import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]


def load(name, service):
    spec = importlib.util.spec_from_file_location(name, ROOT / "services" / service / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


catalog = load("catalog", "catalog")
orders = load("orders", "orders")
worker = load("worker", "worker")


def test_catalog_routes():
    with TestClient(catalog.app) as client:
        products = client.get("/products").json()
        assert len(products) == 6
        assert len({p["id"] for p in products}) == 6
        assert client.get("/products/mug").json()["price_cents"] == 1800
        assert client.get("/products/missing").status_code == 404
        assert client.get("/health/ready").status_code == 200


def test_order_totals_use_catalog_prices():
    body = orders.NewOrder(items=[{"product_id": "mug", "quantity": 2}, {"product_id": "notebook", "quantity": 1}])
    items, total = orders.price_items(body.items, catalog.PRODUCTS)
    assert total == 4800
    assert items[0] == {"product_id": "mug", "name": "Morning mug", "quantity": 2, "price_cents": 1800}


@pytest.mark.parametrize("items", [[], [{"product_id": "mug", "quantity": 0}],
    [{"product_id": "mug", "quantity": 21}], [{"product_id": "mug", "quantity": 1.5}],
    [{"product_id": "mug", "quantity": True}]])
def test_invalid_order_quantities(items):
    with pytest.raises(ValidationError):
        orders.NewOrder(items=items)


@pytest.mark.parametrize("ids", [["unknown"], ["mug", "mug"]])
def test_unknown_and_duplicate_products(ids):
    body = orders.NewOrder(items=[{"product_id": id, "quantity": 1} for id in ids])
    with pytest.raises(HTTPException) as error:
        orders.price_items(body.items, catalog.PRODUCTS)
    assert error.value.status_code == 422


def test_catalog_outage_returns_503_without_writing_order():
    # No lifespan here: the database must never be reached on catalog failure.
    client = TestClient(orders.app)
    with patch.object(orders.httpx, "get", side_effect=httpx.ConnectError("offline")), patch.object(orders, "database") as db:
        response = client.post("/orders", json={"items": [{"product_id": "mug", "quantity": 1}]})
    assert response.status_code == 503
    db.assert_not_called()


def test_worker_callback_requires_token():
    client = TestClient(orders.app)
    with patch.object(orders, "database") as db:
        response = client.post(f"/internal/orders/{uuid4()}/complete")
    assert response.status_code == 403
    db.assert_not_called()


def test_worker_acknowledges_only_after_completion():
    channel, connection = Mock(), Mock()
    events = []
    channel.basic_ack.side_effect = lambda **_: events.append("ack")
    order_id = str(uuid4())
    # httpx.Response requires a request for raise_for_status.
    response = httpx.Response(200, request=httpx.Request("POST", "http://orders/complete"))
    with patch.object(worker.httpx, "post", side_effect=lambda *a, **k: (events.append("complete") or response)) as post:
        worker.process(channel, SimpleNamespace(delivery_tag=7), None, ('{"order_id":"' + order_id + '"}').encode(), connection)
    assert events == ["complete", "ack"]
    assert post.call_args.args[0].endswith(f"/{order_id}/complete")
    channel.basic_ack.assert_called_once_with(delivery_tag=7)
    channel.basic_nack.assert_not_called()


def test_worker_requeues_when_order_service_is_down():
    channel, connection = Mock(), Mock()
    with patch.object(worker.httpx, "post", side_effect=httpx.ConnectError("offline")):
        worker.process(channel, SimpleNamespace(delivery_tag=8), None, ('{"order_id":"' + str(uuid4()) + '"}').encode(), connection)
    channel.basic_ack.assert_not_called()
    channel.basic_nack.assert_called_once_with(delivery_tag=8, requeue=True)


@pytest.mark.parametrize("body", [b"not json", b'{}', b'{"order_id": "invalid"}', b'[]', b'null', b'{"order_id": 123}'])
def test_worker_rejects_malformed_messages(body):
    channel = Mock()
    worker.process(channel, SimpleNamespace(delivery_tag=9), None, body, Mock())
    channel.basic_reject.assert_called_once_with(delivery_tag=9, requeue=False)
    channel.basic_ack.assert_not_called()


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="Set TEST_DATABASE_URL to a disposable PostgreSQL database")
def test_real_database_order_outbox_and_idempotent_completion(monkeypatch):
    monkeypatch.setattr(orders, "DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setattr(orders, "publisher", lambda stop: stop.wait())
    catalog_response = httpx.Response(200, json=catalog.PRODUCTS, request=httpx.Request("GET", "http://catalog/products"))
    order_id = None
    with TestClient(orders.app) as client:
        try:
            with patch.object(orders.httpx, "get", return_value=catalog_response):
                response = client.post("/orders", json={"items": [{"product_id": "mug", "quantity": 2}]})
            assert response.status_code == 201
            order = response.json()
            order_id = order["id"]
            assert order["total_cents"] == 3600
            assert order["status"] == "pending"
            with patch.object(orders.pika, "BlockingConnection", side_effect=orders.pika.exceptions.AMQPConnectionError):
                with pytest.raises(orders.pika.exceptions.AMQPConnectionError):
                    orders.publish_pending()
            with orders.database() as conn:
                assert conn.execute("SELECT published FROM outbox WHERE order_id = %s", (order_id,)).fetchone()["published"] is False
            broker = Mock()
            with patch.object(orders.pika, "BlockingConnection", return_value=broker):
                assert orders.publish_pending() is True
            broker.channel.return_value.confirm_delivery.assert_called_once()
            with orders.database() as conn:
                assert conn.execute("SELECT published FROM outbox WHERE order_id = %s", (order_id,)).fetchone()["published"] is True
            headers = {"X-Internal-Token": orders.INTERNAL_TOKEN}
            first = client.post(f"/internal/orders/{order_id}/complete", headers=headers)
            second = client.post(f"/internal/orders/{order_id}/complete", headers=headers)
            assert first.status_code == second.status_code == 200
            assert first.json()["completed_at"] == second.json()["completed_at"]
            assert client.get(f"/orders/{order_id}").json()["status"] == "completed"
        finally:
            if order_id:
                with orders.database() as conn:
                    conn.execute("DELETE FROM outbox WHERE order_id = %s", (order_id,))
                    conn.execute("DELETE FROM orders WHERE id = %s", (order_id,))
