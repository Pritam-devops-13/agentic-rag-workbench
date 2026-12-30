"""Compare shared conversations in PostgreSQL with their resources in WorkOS, one organization at a time.

    python scripts/reconcile_conversation_shares.py --tenant org_01ABC            # report only
    python scripts/reconcile_conversation_shares.py --tenant org_01ABC --apply    # also remove leftovers

Exit status 0 when both sides agree, 1 otherwise. Needs the WorkOS and POSTGRES_* settings of the environment.
See docs/conversation_sharing.md.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from workos import AsyncWorkOSClient

from ai_engineer_lab.api.org_groups import WorkOSOrgGroups
from ai_engineer_lab.authz.conversation_access import WorkOSConversationAccess
from ai_engineer_lab.authz.conversation_cleanup import reconcile
from ai_engineer_lab.authz.workos_http import WorkOSHttp
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.persistence.chat_store import postgres_chat_store


async def run(tenant: str, apply: bool) -> int:
    settings = get_settings()
    if settings.workos_api_key is None:
        print("WORKOS_API_KEY is not set")
        return 2
    with postgres_chat_store(tenant, settings) as store:
        shared = set(store.shared_ids())
    client = AsyncWorkOSClient(
        api_key=settings.workos_api_key.get_secret_value(),
        client_id=settings.workos_client_id,
        request_timeout=settings.workos_authz_timeout_seconds,
    )
    timeout = settings.workos_authz_timeout_seconds
    # The groups client is needed to clear a group's role before its resource goes: WorkOS leaves that behind otherwise.
    http = WorkOSHttp(settings.workos_api_key.get_secret_value(), timeout=timeout)
    try:
        access = WorkOSConversationAccess(client, timeout=timeout, http=http)
        result = await reconcile(
            access, tenant, shared, apply=apply, groups=WorkOSOrgGroups(http, timeout=timeout)
        )
    finally:
        await http.close()
    print(f"shared in the database: {len(shared)}")
    for conversation_id in result.leftover:
        print(f"LEFTOVER in WorkOS (no shared conversation): {conversation_id}")
    for conversation_id in result.missing:
        print(f"MISSING in WorkOS (shares lost, share it again): {conversation_id}")
    if result.removed:
        print(f"removed {len(result.removed)} leftover resource(s)")
    clean = not result.leftover and not result.missing
    print("consistent" if clean else "differences found")
    return 0 if clean else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True, help="the WorkOS organization id")
    parser.add_argument("--apply", action="store_true", help="remove leftover WorkOS resources")
    args = parser.parse_args()
    return asyncio.run(run(args.tenant, args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
