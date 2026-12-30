"""Provision RabbitMQ for the async jobs: virtual host, least-privilege users, policies, limits.

Idempotent. Run it after the broker first starts, after changing a password or a policy, and after the
broker's data was lost (then start the relay, which redeclares the queues).

    python scripts/broker_setup.py            # apply, then read the broker back and fail on any difference
    python scripts/broker_setup.py --check    # change nothing; exit 1 if the broker differs from the plan

Configuration comes from the environment (passwords are never arguments, so they stay out of process lists):
RABBITMQ_MANAGEMENT_URL, RABBITMQ_ADMIN_USER, RABBITMQ_ADMIN_PASSWORD, RABBITMQ_VHOST,
RABBITMQ_RELAY_PASSWORD, RABBITMQ_WORKER_PASSWORD.
"""

from __future__ import annotations

import argparse
import os
import sys

from ai_engineer_lab.messaging import provisioning


def _required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        sys.exit(f"{name} is not set")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report differences, change nothing")
    args = parser.parse_args(argv)

    admin_user = os.environ.get("RABBITMQ_ADMIN_USER", "admin")
    try:
        state = provisioning.desired_state(
            vhost=os.environ.get("RABBITMQ_VHOST", "/ai-lab"),
            admin_user=admin_user,
            relay_password=_required("RABBITMQ_RELAY_PASSWORD"),
            worker_password=_required("RABBITMQ_WORKER_PASSWORD"),
        )
    except ValueError as exc:
        sys.exit(str(exc))
    client = provisioning.ManagementClient(
        os.environ.get("RABBITMQ_MANAGEMENT_URL", "http://rabbitmq:15672"),
        admin_user,
        _required("RABBITMQ_ADMIN_PASSWORD"),
    )
    try:
        if not args.check:
            for line in provisioning.apply(client, state):
                print(f"ok   {line}")
        problems = provisioning.verify(client, state)
    finally:
        client.close()
    for problem in problems:
        print(f"DIFF {problem}")
    if problems:
        return 1
    print("broker matches the plan")
    return 0


if __name__ == "__main__":
    sys.exit(main())
