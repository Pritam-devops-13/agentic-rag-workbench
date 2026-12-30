"""Move the documents that sit outside any workspace into one, for one organization.

Documents and agents now always belong to a workspace (docs/access_requests.md). Documents uploaded before that live in the
default "General" collection, or in collections created directly under the organization. This puts them in a workspace
(by default one called "Company") so they stay readable and a workspace's people own them.

    python scripts/move_documents_to_workspace.py --tenant org_01ABC                  # report only
    python scripts/move_documents_to_workspace.py --tenant org_01ABC --apply          # do it
    python scripts/move_documents_to_workspace.py --tenant org_01ABC --apply --workspace Company --collection "Company documents"
    python scripts/move_documents_to_workspace.py --tenant org_01ABC --ensure-watch-collections [--apply]   # no documents move

What --apply does (every step can be repeated: running it twice changes nothing the second time):

1. finds or creates the workspace (and its WorkOS `project` resource);
2. finds or creates a collection in it for the documents of "General" (and its WorkOS `collection` resource);
3. moves each document of "General" into that collection (recorded in the document's ledger as ``moved``);
4. moves each collection that sits directly under the organization into the workspace (its documents go with it, and its
   WorkOS resource is re-parented, so who can read it changes at once);
5. makes sure the workspace has its watch collection ("Watched files - <workspace>", where files an administrator drops
   in the workspace's watch folder are indexed; workspaces created before that existed lack it).

``--ensure-watch-collections`` does only step 5, for every workspace, and moves nothing.

It does NOT decide who is in the workspace. Afterwards give the people who should read the material a role in it
(for everyone: an AuthKit group with the `member` role on the workspace, in the People & access screen), or the documents
become readable only to administrators and the workspace's own people.

Needs the WorkOS and POSTGRES_* settings of the environment. Exit status 0 on success, 2 on a setup problem.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ai_engineer_lab.rag.tenant_store import (
    DEFAULT_COLLECTION,
    RESTRICTED,
    Project,
    ProjectNotFound,
    TenantPgVectorStore,
    watch_collection_name,
)

DEFAULT_WORKSPACE = "Company"
DEFAULT_COLLECTION_NAME = "Company documents"
ACTOR = "migration"


@dataclass
class Report:
    workspace: str
    workspace_id: str | None = None
    collection_id: str | None = None
    general_documents: int = 0
    legacy_collections: list[str] = field(default_factory=list)
    moved_documents: int = 0
    moved_collections: int = 0
    created_workspace: bool = False
    created_collection: bool = False
    # Workspaces with no watch collection (report only), and the ones that got one now.
    missing_watch: list[str] = field(default_factory=list)
    created_watch: list[str] = field(default_factory=list)

    move: bool = True

    def _move_lines(self, apply: bool) -> list[str]:
        verb = "moved" if apply else "would move"
        out = [
            f"documents in General: {self.general_documents}",
            f"collections directly under the organization: {len(self.legacy_collections)}",
            *(f"  - {name}" for name in self.legacy_collections),
        ]
        if apply:
            out += [
                f"workspace {self.workspace!r}: {'created' if self.created_workspace else 'found'}",
                f"collection in it: {'created' if self.created_collection else 'found'}",
            ]
        out += [
            f"{verb} {self.moved_documents if apply else self.general_documents} document(s) from General",
            f"{verb} {self.moved_collections if apply else len(self.legacy_collections)} collection(s) into the workspace",
        ]
        return out

    def lines(self, apply: bool) -> list[str]:
        out: list[str] = self._move_lines(apply) if self.move else []
        if apply:
            out.append(f"watch collections created: {len(self.created_watch)}")
            out += [f"  - {name}" for name in self.created_watch]
        else:
            out.append(f"workspaces without a watch collection: {len(self.missing_watch)}")
            out += [f"  - {name}" for name in self.missing_watch]
            out.append("(they get one when this is run with --apply)")
        return out


async def ensure_watch_collection(
    store: TenantPgVectorStore, collections: Any, tenant: str, project: Project, actor: str
) -> bool:
    """Give the workspace its watch collection and its WorkOS resource. True when one was created now.

    Safe to repeat and to resume: a collection of the right name left by an earlier failed run is adopted, and the WorkOS
    resource is created if it is not there (``ensure_resource`` is harmless when it is)."""
    name = watch_collection_name(project.name)
    created = False
    existing = (
        project.watch_collection_id
        if project.watch_collection_id
        else next(
            (
                c.collection_id
                for c in store.list_collections()
                if c.project_id == project.project_id and c.name.casefold() == name.casefold()
            ),
            None,
        )
    )
    if existing is None:
        existing = store.create_collection(
            name, created_by=actor, visibility=RESTRICTED, project_id=project.project_id
        ).collection_id
        created = True
    await collections.ensure_resource(
        tenant, existing, name, parent=("project", project.project_id)
    )
    if project.watch_collection_id != existing:
        store.set_watch_collection(project.project_id, existing)
        created = True
    return created


async def _ensure_all_watch_collections(
    store: TenantPgVectorStore,
    collections: Any,
    tenant: str,
    actor: str,
    *,
    apply: bool,
    report: Report,
) -> Report:
    for existing in store.list_projects():
        if apply:
            if await ensure_watch_collection(store, collections, tenant, existing, actor):
                report.created_watch.append(existing.name)
        elif not existing.watch_collection_id:
            report.missing_watch.append(existing.name)
    return report


def _missing_watch_names(store: TenantPgVectorStore, workspace: str) -> list[str]:
    missing = [p.name for p in store.list_projects() if not p.watch_collection_id]
    wanted_name = " ".join(workspace.split()).casefold()
    if not any(p.name.casefold() == wanted_name for p in store.list_projects()):
        missing.append(workspace + " (to be created)")
    return missing


async def _move_general_documents(
    store: TenantPgVectorStore,
    collections: Any,
    tenant: str,
    project: Project,
    parent: tuple[str, str],
    in_general: list[Any],
    *,
    collection: str,
    actor: str,
    report: Report,
) -> None:
    target = next(
        (
            c
            for c in store.list_collections()
            if c.project_id == project.project_id and c.name.casefold() == collection.casefold()
        ),
        None,
    )
    if target is None:
        target = store.create_collection(
            collection, created_by=actor, visibility=RESTRICTED, project_id=project.project_id
        )
        report.created_collection = True
    report.collection_id = target.collection_id
    await collections.ensure_resource(tenant, target.collection_id, target.name, parent=parent)
    await collections.move_resource(tenant, target.collection_id, parent)
    for document in in_general:
        store.move_document(
            document.document_id, target.collection_id, actor_id=actor, actor_role="admin"
        )
        report.moved_documents += 1


async def _move_legacy_collections(
    store: TenantPgVectorStore,
    collections: Any,
    tenant: str,
    project: Project,
    parent: tuple[str, str],
    legacy: list[Any],
    report: Report,
) -> None:
    for old in legacy:
        # The WorkOS parent first: if it fails nothing in the database has changed for this collection.
        await collections.ensure_resource(tenant, old.collection_id, old.name)
        await collections.move_resource(tenant, old.collection_id, parent)
        try:
            store.move_collection(old.collection_id, project.project_id)
        except ProjectNotFound:
            raise SystemExit(
                f"workspace {project.project_id} vanished while moving {old.name!r}"
            ) from None
        report.moved_collections += 1


async def migrate(
    store: TenantPgVectorStore,
    projects: Any,
    collections: Any,
    tenant: str,
    *,
    workspace: str = DEFAULT_WORKSPACE,
    collection: str = DEFAULT_COLLECTION_NAME,
    actor: str = ACTOR,
    apply: bool = False,
    move: bool = True,
) -> Report:
    """Plan (``apply=False``) or carry out the move. ``projects`` and ``collections`` are the WorkOS access objects for the
    two resource types (``WorkOSResourceAccess``). ``move=False`` only ensures every workspace has its watch collection."""
    report = Report(workspace=workspace, move=move)
    if not move:
        return await _ensure_all_watch_collections(
            store, collections, tenant, actor, apply=apply, report=report
        )
    in_general = [
        d
        for d in store.list_documents()
        if (d.collection_id or DEFAULT_COLLECTION) == DEFAULT_COLLECTION
    ]
    legacy = [
        c
        for c in store.list_collections()
        if c.collection_id != DEFAULT_COLLECTION and c.project_id is None
    ]
    report.general_documents = len(in_general)
    report.legacy_collections = [c.name for c in legacy]
    if not apply:
        report.missing_watch = _missing_watch_names(store, workspace)
        return report

    wanted = " ".join(workspace.split()).casefold()
    project = next((p for p in store.list_projects() if p.name.casefold() == wanted), None)
    if project is None:
        project = store.create_project(workspace, created_by=actor)
        report.created_workspace = True
    report.workspace_id = project.project_id
    await projects.ensure_resource(tenant, project.project_id, project.name)
    if await ensure_watch_collection(store, collections, tenant, project, actor):
        report.created_watch.append(project.name)

    parent = ("project", project.project_id)
    if in_general:
        await _move_general_documents(
            store,
            collections,
            tenant,
            project,
            parent,
            in_general,
            collection=collection,
            actor=actor,
            report=report,
        )
    await _move_legacy_collections(store, collections, tenant, project, parent, legacy, report)
    return report


async def run(
    tenant: str, workspace: str, collection: str, actor: str, apply: bool, move: bool = True
) -> int:
    from workos import AsyncWorkOSClient

    from ai_engineer_lab.authz.resource_access import COLLECTION, PROJECT, WorkOSResourceAccess
    from ai_engineer_lab.authz.workos_http import WorkOSHttp
    from ai_engineer_lab.core.config import get_settings
    from ai_engineer_lab.rag.tenant_store import postgres_tenant_vector_store
    from ai_engineer_lab.rag.vector_store import HashingEmbedder

    settings = get_settings()
    if settings.workos_api_key is None:
        print("WORKOS_API_KEY is not set")
        return 2
    timeout = settings.workos_authz_timeout_seconds
    client = AsyncWorkOSClient(
        api_key=settings.workos_api_key.get_secret_value(),
        client_id=settings.workos_client_id,
        request_timeout=timeout,
    )
    http = WorkOSHttp(settings.workos_api_key.get_secret_value(), timeout=timeout)
    try:
        projects = WorkOSResourceAccess(client, PROJECT, timeout=timeout, http=http)
        collections = WorkOSResourceAccess(client, COLLECTION, timeout=timeout, http=http)
        with postgres_tenant_vector_store(HashingEmbedder(), tenant) as store:
            report = await migrate(
                store,
                projects,
                collections,
                tenant,
                workspace=workspace,
                collection=collection,
                actor=actor,
                apply=apply,
                move=move,
            )
    finally:
        await http.close()
    for line in report.lines(apply):
        print(line)
    if not apply:
        print("report only: run again with --apply to do it")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--tenant", required=True, help="the WorkOS organization id (org_...)")
    parser.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="workspace to move into")
    parser.add_argument(
        "--collection", default=DEFAULT_COLLECTION_NAME, help="collection for General's documents"
    )
    parser.add_argument(
        "--actor", default=ACTOR, help="who the ledger records as having moved them"
    )
    parser.add_argument(
        "--ensure-watch-collections",
        action="store_true",
        help="only give every workspace its watch collection; move nothing",
    )
    parser.add_argument(
        "--apply", action="store_true", help="make the changes (default: report only)"
    )
    args = parser.parse_args()
    sys.exit(
        asyncio.run(
            run(
                args.tenant,
                args.workspace,
                args.collection,
                args.actor,
                args.apply,
                not args.ensure_watch_collections,
            )
        )
    )


if __name__ == "__main__":
    main()
