"""Document ingestion as a background job, end to end on the disposable stack.

Real pieces: the FastAPI route, PostgreSQL with pgvector, RabbitMQ, the relay, the worker, and an MLflow
server of the production version with workspaces enabled. Not real: the WorkOS login (the principal is
supplied) and the embedder (the project's own deterministic ``HashingEmbedder``).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import uuid

import mlflow
import pytest
from job_api_support import (  # noqa: F401 - real_services is a fixture, used through pytestmark
    ADMIN,
    OTHER_ORG_ADMIN,
    Api,
    api_scenario,
    real_services,
    wait_for_state,
)

from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.jobs.states import JobState
from ai_engineer_lab.rag.tenant_store import postgres_tenant_vector_store
from ai_engineer_lab.rag.vector_store import HashingEmbedder
from ai_engineer_lab.tracking.experiments import EXPERIMENT_INGESTION
from ai_engineer_lab.tracking.workspaces import tenant_mlflow_workspace

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("real_services")]

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# The route records the creator from the session; with authentication off that is the development user.
UPLOADER = AuthenticatedUser(user_id="dev-user", tenant_id="org_it", role="member")
ASYNC = {"Prefer": "respond-async"}


def docx_bytes(*paragraphs: str, saved_by: str = "") -> bytes:
    """``saved_by`` changes the file's bytes without touching its text, as saving a copy in Word does."""
    import docx

    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    document.core_properties.comments = saved_by
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


REPORT = docx_bytes(
    "Quarterly revenue grew by twelve percent, driven by the enterprise segment.",
    "Operating costs were flat compared with the previous quarter.",
    "Headcount rose by ten engineers in the platform team.",
)


async def upload(api: Api, who=UPLOADER, content=REPORT, name="report.docx", headers=ASYNC):
    return await api.call(
        who, "POST", "/rag/documents", files={"file": (name, content, DOCX)}, headers=headers
    )


def documents(tenant_id: str = "org_it"):
    with postgres_tenant_vector_store(HashingEmbedder(), tenant_id) as store:
        return store.list_documents()


def ingestion_runs(tenant_id: str, job_id: str):
    settings = get_settings()
    with tenant_mlflow_workspace(settings, tenant_id):
        return mlflow.search_runs(
            experiment_names=[EXPERIMENT_INGESTION],
            filter_string=f"tags.job_id = '{job_id}'",
            output_format="list",
        )


@api_scenario
async def test_an_async_upload_is_indexed_by_a_worker_and_tracked_in_mlflow(harness, api) -> None:
    queued = await upload(api)
    assert queued.status_code == 202, queued.text
    job_id = queued.json()["job_id"]
    assert documents() == [], "nothing is indexed inside the request"

    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    finished = await wait_for_state(api, job_id, "COMPLETED", who=UPLOADER)

    assert (
        finished["result"]["filename"] == "report.docx" and finished["result"]["chunk_count"] >= 1
    )
    (document,) = documents()
    assert document.document_id == finished["result"]["document_id"]
    assert document.created_by == "dev-user"
    assert document.content_sha256 == hashlib.sha256(REPORT).hexdigest()
    with postgres_tenant_vector_store(HashingEmbedder(), "org_it") as store:
        hits = store.search("quarterly revenue growth", limit=3)
    assert hits and "revenue" in hits[0].text.lower(), "the indexed document is retrievable"

    (run,) = ingestion_runs("org_it", job_id)
    assert run.data.tags["correlation_id"] and run.data.tags["document_id"] == document.document_id
    assert run.data.params["file_type"] == "docx"
    assert run.data.metrics["chunk_count"] == finished["result"]["chunk_count"]


@api_scenario
async def test_the_progress_a_user_watches_names_the_stage_the_worker_is_in(harness, api) -> None:
    job_id = (await upload(api)).json()["job_id"]
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    await wait_for_state(api, job_id, "COMPLETED", who=UPLOADER)

    events = (await api.call(UPLOADER, "GET", f"/jobs/{job_id}/events")).json()

    names = [e["event"] for e in events]
    assert names[0] == "created" and names[-1] == "completed"
    assert (
        "started" in names and names.count("stage") >= 2
    )  # extracting, chunking and indexing are reported


@api_scenario
async def test_uploading_the_same_file_again_replaces_it_instead_of_duplicating_it(
    harness, api
) -> None:
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    first = (await upload(api)).json()["job_id"]
    await wait_for_state(api, first, "COMPLETED", who=UPLOADER)

    second = (await upload(api)).json()["job_id"]
    await wait_for_state(api, second, "COMPLETED", who=UPLOADER)

    assert second != first
    assert len(documents()) == 1, "same content, same document: indexing is idempotent"
    assert len(ingestion_runs("org_it", first)) == 1 and len(ingestion_runs("org_it", second)) == 1


@api_scenario
async def test_a_re_saved_copy_of_a_file_is_its_next_version_and_reuses_every_passage(
    harness, api
) -> None:
    """The bytes differ, the name and the words do not. Under one name it is the next version of the same document
    (docs/document_versioning.md), every passage keeps its vector, and only the new version is searched. (Chunk ids
    used to hash only name, position and text, so this upload once failed on the table's key.)"""
    first = docx_bytes("Quarterly revenue grew.", "Costs were flat.", saved_by="saved on Monday")
    second = docx_bytes("Quarterly revenue grew.", "Costs were flat.", saved_by="saved on Tuesday")
    assert first != second
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    one = (await upload(api, content=first, name="report.docx")).json()["job_id"]
    await wait_for_state(api, one, "COMPLETED", who=UPLOADER)

    two = (await upload(api, content=second, name="report.docx")).json()["job_id"]
    done = await wait_for_state(api, two, "COMPLETED", who=UPLOADER)

    assert done["attempt"] == 1, "no retry was needed"
    assert (done["result"]["version"], done["result"]["change"]) == (2, "updated")
    assert done["result"]["chunks_embedded"] == 0, (
        "the words did not change, so nothing is embedded again"
    )
    assert len(documents()) == 1, "one document, now at version 2"
    with postgres_tenant_vector_store(HashingEmbedder(), "org_it") as store:
        hits = store.search("quarterly revenue", limit=10)
        assert {h.metadata["version"] for h in hits} == {2}, (
            "only the published version is searched"
        )


@api_scenario
async def test_the_same_words_under_another_name_are_another_document_without_colliding(
    harness, api
) -> None:
    content = docx_bytes("Quarterly revenue grew.", "Costs were flat.", saved_by="saved on Monday")
    copy = docx_bytes("Quarterly revenue grew.", "Costs were flat.", saved_by="saved on Tuesday")
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    one = (await upload(api, content=content, name="report.docx")).json()["job_id"]
    await wait_for_state(api, one, "COMPLETED", who=UPLOADER)

    two = (await upload(api, content=copy, name="report (copy).docx")).json()["job_id"]
    done = await wait_for_state(api, two, "COMPLETED", who=UPLOADER)

    assert done["attempt"] == 1 and done["result"]["change"] == "created"
    assert len(documents()) == 2, "two names, two documents, each with its own chunks"
    with postgres_tenant_vector_store(HashingEmbedder(), "org_it") as store:
        assert len(store.search("quarterly revenue", limit=10)) == 2


@api_scenario
async def test_a_file_that_looks_like_a_pdf_but_is_not_fails_the_job_with_a_message_not_a_stack_trace(
    harness, api
) -> None:
    job_id = (await upload(api, content=b"%PDF-1.4 definitely not a pdf", name="scan.pdf")).json()[
        "job_id"
    ]
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])

    failed = await wait_for_state(api, job_id, "FAILED", who=UPLOADER)

    assert failed["attempt"] == 1, "a permanent failure is not retried"
    assert (
        failed["error"]["class"] == "permanent" and failed["error"]["code"] == "document_unreadable"
    )
    assert "scan.pdf" in failed["error"]["message"] or "read" in failed["error"]["message"]
    assert "Traceback" not in str(failed) and documents() == []
    job = harness.repo.get_job(job_id)
    assert job.has_blob is False or harness.repo.blob(job_id) is not None, (
        "kept so that an operator can replay"
    )


@api_scenario
async def test_the_documents_of_one_organization_are_invisible_to_another_through_the_whole_pipeline(
    harness, api
) -> None:
    job_id = (await upload(api)).json()["job_id"]
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])
    await wait_for_state(api, job_id, "COMPLETED", who=UPLOADER)

    assert len(documents("org_it")) == 1
    assert documents("org_elsewhere") == []
    assert (await api.call(OTHER_ORG_ADMIN, "GET", f"/jobs/{job_id}")).status_code == 404
    listed = await api.call(OTHER_ORG_ADMIN, "GET", "/rag/documents")
    assert listed.status_code == 200 and listed.json() == []
    assert (await api.call(ADMIN, "GET", "/rag/documents")).json()[0]["filename"] == "report.docx"


@api_scenario
async def test_a_large_file_waits_for_the_bulk_lane_while_small_ones_flow_past_it(
    harness, api
) -> None:
    small = docx_bytes("A short note about the roadmap.")
    big = docx_bytes(
        *[f"Section {i}: " + "substantial text to enlarge the file. " * 60 for i in range(60)]
    )
    api.configure(jobs_fast_lane_max_bytes=(len(small) + len(big)) // 2)
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])  # no bulk worker yet

    big_job = (await upload(api, content=big, name="big.docx")).json()["job_id"]
    small_job = (await upload(api, content=small, name="small.docx")).json()["job_id"]

    assert harness.repo.get_job(big_job).lane == "ingest.bulk"
    assert harness.repo.get_job(small_job).lane == "ingest.fast"
    await wait_for_state(api, small_job, "COMPLETED", who=UPLOADER)
    await asyncio.sleep(1.5)  # long enough for a wrongly routed big job to have been taken
    assert harness.repo.get_job(big_job).state in (JobState.PENDING, JobState.QUEUED)
    await harness.start_worker(["q.ingest.bulk"])
    await wait_for_state(api, big_job, "COMPLETED", who=UPLOADER, timeout=60)


@api_scenario
async def test_a_deleted_mlflow_experiment_fails_the_job_closed_and_does_not_resurrect_it(
    harness, api
) -> None:
    # A fresh organization per run: the disposable MLflow keeps its workspaces between runs, and a deleted
    # experiment keeps its name, so it could not be created a second time.
    tenant = "org_gone" + uuid.uuid4().hex[:8]
    gone = AuthenticatedUser(user_id="dev-user", tenant_id=tenant, role="member")
    settings = get_settings()
    with tenant_mlflow_workspace(settings, tenant):
        experiment_id = mlflow.create_experiment(EXPERIMENT_INGESTION)
        mlflow.delete_experiment(experiment_id)
    job_id = (await upload(api, who=gone)).json()["job_id"]
    await harness.start_relay()
    await harness.start_worker(["q.ingest.fast"])

    failed = await wait_for_state(api, job_id, "FAILED", who=gone)

    assert failed["error"]["code"] == "experiment_unavailable" and failed["attempt"] == 1
    assert documents(tenant) == [], (
        "nothing is indexed into an organization whose tracking was erased"
    )
    with tenant_mlflow_workspace(settings, tenant):
        assert mlflow.get_experiment(experiment_id).lifecycle_stage == "deleted"
