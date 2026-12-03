"""Exercise the real stack, using only Python's standard library."""
import json
import os
import time
from urllib.request import Request, urlopen

BASE_URL = os.environ.get("SHOP_URL", "http://localhost:8080").rstrip("/")


def request(path, data=None):
    payload = json.dumps(data).encode() if data is not None else None
    req = Request(BASE_URL + path, data=payload, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=10) as response:
        return json.load(response)


def main():
    products = request("/api/catalog/products")
    assert len(products) == 6, "Expected six catalog products"
    order = request("/api/orders", {"items": [{"product_id": "mug", "quantity": 2}]})
    assert order["status"] == "pending"
    assert order["total_cents"] == 3600, "Incorrect server-calculated total"
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        current = request(f'/api/orders/{order["id"]}')
        if current["status"] == "completed":
            assert current["completed_at"] is not None
            print(f'PASS: order {order["id"]} went from pending to completed ($36.00).')
            return
        time.sleep(1)
    raise SystemExit("FAIL: order did not complete in 90 seconds. Check worker and RabbitMQ logs.")


if __name__ == "__main__":
    main()
