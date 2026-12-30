"""scripts/move_documents_to_workspace.py: documents outside any workspace go into one, and nothing changes the second time.

The real PostgreSQL store and the workspace tests' fake WorkOS. What these pin down: a report changes nothing; applying
creates the workspace and its collection (with their WorkOS resources), moves General's documents into it (recorded in
each document's ledger) and re-parents collections that sat directly under the organization; the people of the workspace
then read the documents; running it again is a no-op.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest
from test_collections import upload
from test_workspace_routes import ALICE, BOB, CARA, ORG, h  # noqa: F401

from ai_engineer_lab.rag.tenant_store import DEFAULT_COLLECTION

pytestmark = pytest.mark.integration

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "move_documents_to_workspace.py"


def load():
    spec = importlib.util.spec_from_file_location("move_documents_to_workspace", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass in the script needs its module to be importable
    spec.loader.exec_module(module)
    return module


def run(h, apply: bool, **kwargs):  # noqa: F811
    module = load()
    return asyncio.run(
        module.migrate(h.store, h.projects, h.collections, ORG, apply=apply, **kwargs)
    )


def legacy(h):  # noqa: F811
    """Two documents in General, and an open collection and a restricted one directly under the organization."""
    upload(h.store, "policy.pdf", "holiday policy", collection=None)
    upload(h.store, "handbook.pdf", "employee handbook", collection=None)
    open_collection = h.store.create_collection("Policies", created_by="alice", visibility="org")
    restricted = h.store.create_collection("Board", created_by="alice", visibility="restricted")
    upload(h.store, "minutes.pdf", "board minutes", collection=restricted.collection_id)
    return open_collection, restricted


def where(h):  # noqa: F811
    return {d.filename: d.collection_id for d in h.store.list_documents()}


def test_a_report_changes_nothing(h) -> None:  # noqa: F811
    legacy(h)
    before = where(h)
    report = run(h, apply=False)
    assert report.general_documents == 2
    assert sorted(report.legacy_collections) == ["Board", "Policies"]
    assert where(h) == before
    assert h.store.list_projects() == []
    assert any("report" in line or "would move" in line for line in report.lines(False))


def test_applying_puts_everything_in_a_workspace_and_the_workspaces_people_read_it(h) -> None:  # noqa: F811
    open_collection, restricted = legacy(h)
    report = run(h, apply=True)
    assert (report.moved_documents, report.moved_collections) == (2, 2)
    [workspace] = h.store.list_projects()
    assert workspace.name == "Company" and report.created_workspace and report.created_collection
    assert ("project", workspace.project_id) in h.w.parent  # a WorkOS resource for the workspace

    target = report.collection_id
    assert h.w.parent[("collection", target)] == ("project", workspace.project_id)
    for old in (open_collection, restricted):
        assert h.w.parent[("collection", old.collection_id)] == ("project", workspace.project_id)
        assert h.store.get_collection(old.collection_id).project_id == workspace.project_id
    placed = where(h)
    assert placed["policy.pdf"] == placed["handbook.pdf"] == target  # nothing left in General
    assert DEFAULT_COLLECTION not in placed.values()
    assert placed["minutes.pdf"] == restricted.collection_id
    ledger = h.store.list_events(
        next(d for d in h.store.list_documents() if d.filename == "policy.pdf").document_id
    )
    assert ledger[-1].event == "moved" and ledger[-1].actor_id == "migration"

    # Nobody is in the workspace yet, so only an administrator reads; then a member is given a role and reads it all.
    assert h.listed(BOB) == set() and h.listed(CARA) == set()
    assert h.listed(ALICE) == {"policy.pdf", "handbook.pdf", "minutes.pdf"}
    h.as_(ALICE).post(
        f"/projects/{workspace.project_id}/members", json={"user_id": "bob", "role": "member"}
    )
    assert h.listed(BOB) == {"policy.pdf", "handbook.pdf", "minutes.pdf"}
    assert h.listed(CARA) == set()


def test_running_it_twice_changes_nothing_the_second_time(h) -> None:  # noqa: F811
    legacy(h)
    run(h, apply=True)
    snapshot = (
        where(h),
        [(p.name) for p in h.store.list_projects()],
        len(h.store.list_collections()),
    )
    again = run(h, apply=True)
    assert (again.moved_documents, again.moved_collections) == (0, 0)
    assert not again.created_workspace and not again.created_collection
    assert (
        where(h),
        [(p.name) for p in h.store.list_projects()],
        len(h.store.list_collections()),
    ) == snapshot


def test_an_existing_workspace_and_collection_are_reused_by_name(h) -> None:  # noqa: F811
    upload(h.store, "policy.pdf", "holiday policy", collection=None)
    pid = h.project("Company")
    existing = h.collection("Company documents", project=pid)
    report = run(h, apply=True)
    assert not report.created_workspace and not report.created_collection
    assert report.collection_id == existing and report.workspace_id == pid
    assert where(h)["policy.pdf"] == existing


def test_nothing_to_move_creates_nothing(h) -> None:  # noqa: F811
    report = run(h, apply=True)
    assert (report.moved_documents, report.moved_collections) == (0, 0)
    assert not report.created_collection and report.collection_id is None


# ── the watch collection ─────────────────────────────────────────────────────


def old_workspace(h, name: str) -> str:  # noqa: F811
    """A workspace made before watch collections existed: a row and its WorkOS resource, nothing else."""
    project = h.store.create_project(name, created_by="alice")
    asyncio.run(h.projects.ensure_resource(ORG, project.project_id, project.name))
    return project.project_id


def test_applying_gives_the_company_workspace_its_watch_collection(h) -> None:  # noqa: F811
    legacy(h)
    report = run(h, apply=True)
    [workspace] = h.store.list_projects()
    watch = workspace.watch_collection_id
    assert watch and report.created_watch == ["Company"]
    assert h.store.get_collection(watch).name == "Watched files - Company"
    assert h.w.parent[("collection", watch)] == ("project", workspace.project_id)
    assert any("watch collections created: 1" in line for line in report.lines(True))

    again = run(h, apply=True)
    assert again.created_watch == []
    assert h.store.get_project(workspace.project_id).watch_collection_id == watch


def test_a_report_lists_the_workspaces_without_a_watch_collection_and_changes_nothing(h) -> None:  # noqa: F811
    old_workspace(h, "Finance")
    report = run(h, apply=False, move=False)
    assert report.missing_watch == ["Finance"]
    assert [p.watch_collection_id for p in h.store.list_projects()] == [None]
    assert any("without a watch collection: 1" in line for line in report.lines(False))


def test_ensure_watch_collections_covers_every_workspace_and_moves_nothing(h) -> None:  # noqa: F811
    legacy(h)
    before = where(h)
    finance, legal = old_workspace(h, "Finance"), old_workspace(h, "Legal")
    made = h.project("Newer")  # made through the route: it already has one
    already = h.store.get_project(made).watch_collection_id

    report = run(h, apply=True, move=False)

    assert sorted(report.created_watch) == ["Finance", "Legal"]
    assert where(h) == before  # no document moved
    assert not any(p.name == "Company" for p in h.store.list_projects())
    for pid in (finance, legal):
        watch = h.store.get_project(pid).watch_collection_id
        assert watch and h.w.parent[("collection", watch)] == ("project", pid)
    assert h.store.get_project(made).watch_collection_id == already

    assert run(h, apply=True, move=False).created_watch == []  # a second run changes nothing


def test_a_run_that_stopped_after_creating_the_collection_is_resumed_not_duplicated(h) -> None:  # noqa: F811
    pid = old_workspace(h, "Finance")
    half = h.store.create_collection(
        "Watched files - Finance", created_by="migration", visibility="restricted", project_id=pid
    )  # the earlier run died before it was recorded on the workspace
    report = run(h, apply=True, move=False)
    assert report.created_watch == ["Finance"]
    assert h.store.get_project(pid).watch_collection_id == half.collection_id
    assert h.w.parent[("collection", half.collection_id)] == ("project", pid)
