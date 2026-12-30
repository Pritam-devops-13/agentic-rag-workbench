"""Publishing outbox rows to RabbitMQ with publisher confirms.

The outcome is classified because each one needs a different reaction from the relay:

* ``CONFIRMED``: the broker has the message. Mark the row published.
* ``BACKPRESSURE``: the broker nacked it (the queue is full). Not a fault: keep the row, try later.
* ``UNROUTABLE``: no queue is bound for the routing key (topology missing). Keep the row, redeclare, try later.
* ``UNKNOWN``: no answer in time or the connection dropped mid-publish. The message may or may not have
  arrived, so the row is sent again; a duplicate is harmless because the worker's claim is a compare-and-set.
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

import aio_pika
from aio_pika.exceptions import AMQPError, DeliveryError

from ai_engineer_lab.jobs.lanes import JOBS_EXCHANGE
from ai_engineer_lab.jobs.repository import OutboxRow


class PublishOutcome(StrEnum):
    CONFIRMED = "confirmed"
    BACKPRESSURE = "backpressure"
    UNROUTABLE = "unroutable"
    UNKNOWN = "unknown"


class JobPublisher:
    def __init__(
        self, connection: aio_pika.abc.AbstractRobustConnection, *, confirm_timeout: float = 10.0
    ) -> None:
        self._connection = connection
        self._confirm_timeout = confirm_timeout
        self._channel: aio_pika.abc.AbstractChannel | None = None
        self._exchange: aio_pika.abc.AbstractExchange | None = None

    async def _ensure(self) -> aio_pika.abc.AbstractExchange:
        if self._channel is None or self._channel.is_closed:
            # confirms: every publish waits for the broker's ack or nack.
            # on_return_raises: an unroutable mandatory message raises instead of vanishing silently.
            self._channel = await self._connection.channel(
                publisher_confirms=True, on_return_raises=True
            )
            self._exchange = await self._channel.get_exchange(JOBS_EXCHANGE, ensure=False)
        assert self._exchange is not None
        return self._exchange

    @property
    def channel(self) -> Any:
        return self._channel

    async def publish(self, row: OutboxRow) -> PublishOutcome:
        message = aio_pika.Message(
            body=json.dumps(row.body).encode(),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=row.message_id,
            correlation_id=row.headers.get("correlation_id"),
            headers={k: v for k, v in row.headers.items() if v is not None},
        )
        try:
            exchange = await self._ensure()
            await exchange.publish(
                message, routing_key=row.routing_key, mandatory=True, timeout=self._confirm_timeout
            )
        # PublishError is a subclass of DeliveryError, so it has to be caught first.
        except aio_pika.exceptions.PublishError as exc:
            # a returned (unroutable) message; the reply text is NO_ROUTE
            if "NO_ROUTE" in str(exc):
                return PublishOutcome.UNROUTABLE
            self._channel = None
            self._exchange = None
            return PublishOutcome.UNKNOWN
        except DeliveryError:
            return PublishOutcome.BACKPRESSURE  # the broker nacked it: the queue is full
        except (AMQPError, OSError):
            self._channel = None  # open a fresh channel next time
            self._exchange = None
            return PublishOutcome.UNKNOWN
        return PublishOutcome.CONFIRMED

    async def close(self) -> None:
        if self._channel is not None and not self._channel.is_closed:
            await self._channel.close()
        self._channel = None
        self._exchange = None
