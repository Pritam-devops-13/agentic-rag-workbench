"""Connecting to RabbitMQ and staying connected.

``aio_pika.connect_robust`` reconnects by itself after a connection has been made, but the *first* connect
fails at once when the broker is down, so starting a container before the broker would crash it. These
helpers add the missing retry, with exponential backoff and a stop signal.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
from typing import Any

import aio_pika

from ai_engineer_lab.core.config import Settings

logger = logging.getLogger(__name__)


def ssl_context(settings: Settings) -> ssl.SSLContext | None:
    if not settings.rabbitmq_tls:
        return None
    return ssl.create_default_context(cafile=settings.rabbitmq_ca_file or None)


def connection_options(settings: Settings) -> dict[str, Any]:
    """Keyword arguments for ``aio_pika.connect_robust`` (also used by tests to check the TLS setting)."""
    password = settings.rabbitmq_password.get_secret_value() if settings.rabbitmq_password else ""
    context = ssl_context(settings)
    options: dict[str, Any] = {
        "host": settings.rabbitmq_host,
        "port": settings.rabbitmq_port,
        "login": settings.rabbitmq_user,
        "password": password,
        "virtualhost": settings.rabbitmq_vhost,
        "timeout": 10,
        "heartbeat": 30,
        "client_properties": {"connection_name": f"ai-lab-{settings.rabbitmq_user or 'anonymous'}"},
    }
    if context is not None:
        options["ssl"] = True
        options["ssl_context"] = context
    return options


async def wait_or_stop(stop: asyncio.Event, seconds: float) -> None:
    """Sleep up to ``seconds``, waking immediately when ``stop`` is set."""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            await stop.wait()


async def connect_with_backoff(
    settings: Settings,
    stop: asyncio.Event,
    *,
    initial_delay: float = 1.0,
    max_delay: float = 30.0,
) -> aio_pika.abc.AbstractRobustConnection | None:
    """Connect, retrying while the broker is unreachable. Returns None if ``stop`` is set first."""
    delay = initial_delay
    while not stop.is_set():
        try:
            return await aio_pika.connect_robust(**connection_options(settings))
        except Exception as exc:  # network, DNS, authentication, vhost not yet created
            logger.warning(
                "RabbitMQ not available (%s); retrying in %.0fs", type(exc).__name__, delay
            )
            await wait_or_stop(stop, delay)
            delay = min(max_delay, delay * 2)
    return None
