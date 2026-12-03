import json
import logging
import os
import signal
from uuid import UUID

import httpx
import pika

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("worker")
RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://shop:classroom-mq@localhost:5672/%2F")
ORDERS_URL = os.environ.get("ORDERS_URL", "http://localhost:8002")
INTERNAL_TOKEN = os.environ.get("INTERNAL_TOKEN", "classroom-worker-token")
PROCESSING_SECONDS = max(0, min(float(os.environ.get("PROCESSING_SECONDS", "5")), 300))


def parse_order_id(body):
    message = json.loads(body)
    if not isinstance(message, dict) or not isinstance(message.get("order_id"), str):
        raise ValueError("Message must contain a string order_id")
    return str(UUID(message["order_id"]))


def process(channel, method, properties, body, connection):
    try:
        order_id = parse_order_id(body)
    except (ValueError, KeyError, TypeError):
        log.error("event=invalid_message")
        channel.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
        return
    try:
        log.info("event=processing_started order_id=%s", order_id)
        # Pika sleep continues handling heartbeats during the demo delay.
        connection.sleep(PROCESSING_SECONDS)
        response = httpx.post(f"{ORDERS_URL}/internal/orders/{order_id}/complete",
                              headers={"X-Internal-Token": INTERNAL_TOKEN}, timeout=5)
        response.raise_for_status()
    except httpx.HTTPError:
        log.exception("event=processing_retry order_id=%s", order_id)
        connection.sleep(3)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return
    channel.basic_ack(delivery_tag=method.delivery_tag)
    log.info("event=processing_completed order_id=%s", order_id)


def main():
    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    while True:
        connection = None
        try:
            params = pika.URLParameters(RABBITMQ_URL)
            params.socket_timeout = 5
            params.blocked_connection_timeout = 10
            connection = pika.BlockingConnection(params)
            channel = connection.channel()
            channel.queue_declare(queue="orders", durable=True)
            channel.basic_qos(prefetch_count=1)
            channel.basic_consume(queue="orders", on_message_callback=lambda ch, m, p, b: process(ch, m, p, b, connection))
            log.info("event=worker_ready")
            channel.start_consuming()
        except KeyboardInterrupt:
            break
        except (pika.exceptions.AMQPError, OSError):
            log.exception("event=broker_reconnect")
            import time
            time.sleep(3)
        finally:
            if connection and connection.is_open:
                try:
                    connection.close()
                except pika.exceptions.AMQPError:
                    pass


if __name__ == "__main__":
    main()
