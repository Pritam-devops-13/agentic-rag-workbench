"""Document originals in SeaweedFS, on the real containers (the storage overlay, unmodified).

Proves what the unit and PostgreSQL tests cannot: that the overlay's SeaweedFS starts with the identities it is
given, that storage-setup leaves a least-privilege, write-once, checksum-verifying store, that both the API and the
ingestion workers store originals there, that every version can be downloaded byte for byte, and what happens
when SeaweedFS is down.

The document routes accept only a verified WorkOS organization (never a client-supplied one), and the stand-in
stack has no WorkOS. So the requests are made *inside the API container* against the real application, with one
thing supplied: who is asking (an administrator of a test organization). Everything else is real: the routes and
the authorization seam, PostgreSQL, MLflow, SeaweedFS, the broker, the relay and the workers.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import uuid
from types import SimpleNamespace

import psycopg
import pytest

pytestmark = pytest.mark.chaos

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# Tenant MLflow workspaces need a WorkOS organization id ("org_..."), as in production.
TENANT = "org_01CHAOSSTORAGE"


def docx(*paragraphs: str) -> bytes:
    import docx as python_docx

    document = python_docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


_IN_CONTAINER = r"""
import base64, json, sys
from fastapi.testclient import TestClient
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.api.authz_deps import current_user
from ai_engineer_lab.api.dependencies import tenant_id_dependency
from ai_engineer_lab.api.main import app

request = json.loads(base64.b64decode(sys.argv[1]))
app.dependency_overrides[tenant_id_dependency] = lambda: request["tenant"]
app.dependency_overrides[current_user] = lambda: AuthenticatedUser("chaos-admin", request["tenant"], "admin")
client = TestClient(app, raise_server_exceptions=False)
files = None
if request.get("file"):
    name, b64, mime = request["file"]
    files = {"file": (name, base64.b64decode(b64), mime)}
response = client.request(request["method"], request["path"], files=files, headers=request.get("headers") or {})
print("@@RESULT@@" + json.dumps({
    "status": response.status_code,
    "headers": dict(response.headers),
    "body": base64.b64encode(response.content).decode(),
}))
"""


def call(stack, method: str, path: str, *, file=None, headers=None) -> SimpleNamespace:
    """One request to the real application, made inside the API container (see the module docstring)."""
    request = {"method": method, "path": path, "tenant": TENANT, "headers": headers or {}}
    if file is not None:
        name, content = file
        request["file"] = (name, base64.b64encode(content).decode(), DOCX)
    encoded = base64.b64encode(json.dumps(request).encode()).decode()
    run = stack.compose(
        "exec", "-T", "api", "python", "-c", _IN_CONTAINER, encoded, check=False, timeout=180
    )
    marker = [line for line in run.stdout.splitlines() if line.startswith("@@RESULT@@")]
    assert marker, f"in-container request failed:\n{run.stdout[-1500:]}\n{run.stderr[-1500:]}"
    result = json.loads(marker[-1][len("@@RESULT@@") :])
    content = base64.b64decode(result["body"])
    return SimpleNamespace(
        status_code=result["status"],
        headers={k.lower(): v for k, v in result["headers"].items()},
        content=content,
        text=content.decode(errors="replace"),
        json=lambda: json.loads(content),
    )


def upload(stack, name: str, content: bytes, *, asynchronous: bool = False) -> SimpleNamespace:
    return call(
        stack,
        "POST",
        "/rag/documents",
        file=(name, content),
        headers={"Prefer": "respond-async"} if asynchronous else {},
    )


def blob_keys(stack, document_id: str) -> dict[int, str | None]:
    with psycopg.connect(stack.dsn) as conn:
        rows = conn.execute(
            "SELECT version, blob_key FROM tenant_document_versions WHERE document_id = %s",
            (document_id,),
        ).fetchall()
    return dict(rows)


def stored(stack, key: str) -> bool:
    from botocore.exceptions import ClientError

    try:
        stack.s3().head_object(Bucket="documents", Key=key)
        return True
    except ClientError:
        return False


def wait_job(stack, job_id: str, states=("COMPLETED", "FAILED"), timeout=180) -> dict:
    return stack.wait_until(
        lambda: (j := call(stack, "GET", f"/jobs/{job_id}").json())["state"] in states and j,
        timeout=timeout,
        interval=2,
        what=f"job {job_id} to reach {states}",
    )


def test_storage_setup_left_a_least_privilege_store(healthy) -> None:
    stack = healthy
    setup = stack.state("storage-setup")
    assert setup.get("State") == "exited" and setup.get("ExitCode") == 0, setup
    assert "storage ready" in stack.logs("storage-setup")

    from botocore.exceptions import ClientError

    with pytest.raises(ClientError) as refused:
        stack.s3().create_bucket(Bucket=f"not-allowed-{uuid.uuid4().hex[:6]}")
    assert refused.value.response["Error"]["Code"] == "AccessDenied"
    # And the setup's own check, run again against the live store, finds nothing wrong.
    check = stack.compose(
        "run", "--rm", "--no-deps", "storage-setup", "python", "scripts/storage_setup.py", "--check"
    )
    assert check.returncode == 0, check.stderr


def test_every_version_s_original_is_kept_and_downloads_byte_for_byte(healthy) -> None:
    stack = healthy
    name = f"Fee Structure {uuid.uuid4().hex[:6]}.docx"
    v1 = docx(
        "Fee structure for the academic year.", "Students can apply for a refund within 15 days."
    )
    v2 = docx(
        "Fee structure for the academic year.", "Students can apply for a refund within 30 days."
    )

    first = upload(stack, name, v1)
    assert first.status_code == 201, first.text
    body = first.json()
    assert (body["version"], body["change"], body["original_stored"]) == (1, "created", True)
    second = upload(stack, name, v2).json()
    assert (second["document_id"], second["version"], second["change"]) == (
        body["document_id"],
        2,
        "updated",
    )
    assert upload(stack, name, v2).json()["change"] == "unchanged"

    doc = body["document_id"]
    keys = blob_keys(stack, doc)
    assert keys == {
        1: f"blobs/{TENANT}/{hashlib.sha256(v1).hexdigest()}",
        2: f"blobs/{TENANT}/{hashlib.sha256(v2).hexdigest()}",
    }
    for version, original in ((1, v1), (2, v2)):
        got = call(stack, "GET", f"/rag/documents/{doc}/versions/{version}/file")
        assert got.status_code == 200 and got.content == original
        assert got.headers["x-content-sha256"] == hashlib.sha256(original).hexdigest()

    diff = call(stack, "GET", f"/rag/documents/{doc}/versions/1/diff/2").json()
    assert any("15 days" in c["text"] for c in diff["removed"])
    assert any("30 days" in c["text"] for c in diff["added"])
    versions = call(stack, "GET", f"/rag/documents/{doc}/versions").json()
    assert [(v["version"], v["state"], v["original_stored"]) for v in versions] == [
        (2, "published", True), (1, "superseded", True),
    ]  # fmt: skip


def test_a_background_upload_stores_its_original_from_the_worker(healthy) -> None:
    stack = healthy
    content = docx(f"Hostel rules {uuid.uuid4()}.")
    accepted = upload(stack, f"hostel-{uuid.uuid4().hex[:6]}.docx", content, asynchronous=True)
    assert accepted.status_code == 202, accepted.text
    job = wait_job(stack, accepted.json()["job_id"])
    assert job["state"] == "COMPLETED", job
    assert stored(stack, f"blobs/{TENANT}/{hashlib.sha256(content).hexdigest()}"), (
        "the worker must have the storage settings (docker-compose.storage-messaging.yml)"
    )


def test_with_seaweedfs_down_uploads_fail_safely_and_a_replay_finishes_the_job(healthy) -> None:
    stack = healthy
    content = docx(f"Library opening hours {uuid.uuid4()}.")
    name = f"library-{uuid.uuid4().hex[:6]}.docx"
    stack.compose("stop", "seaweedfs")
    try:
        refused = upload(stack, name, content)
        assert refused.status_code == 503 and refused.headers.get("retry-after"), refused.text
        with psycopg.connect(stack.dsn) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM tenant_document_versions WHERE filename = %s", (name,)
                ).fetchone()[0]
                == 0
            ), "nothing is indexed without its original"

        accepted = upload(stack, name, content, asynchronous=True)
        assert accepted.status_code == 202, (
            "the upload is still accepted: the file waits in the job"
        )
        failed = wait_job(stack, accepted.json()["job_id"])
        assert failed["state"] == "FAILED", failed
    finally:
        stack.compose("start", "seaweedfs")
    stack.wait_healthy("seaweedfs")

    replayed = call(stack, "POST", f"/jobs/{failed['job_id']}/replay")
    assert replayed.status_code in (200, 202), replayed.text
    done = wait_job(stack, failed["job_id"])
    assert done["state"] == "COMPLETED", done
    assert stored(stack, f"blobs/{TENANT}/{hashlib.sha256(content).hexdigest()}")


def test_originals_survive_a_seaweedfs_restart(healthy) -> None:
    stack = healthy
    content = docx(f"Exam calendar {uuid.uuid4()}.")
    doc = upload(stack, f"exams-{uuid.uuid4().hex[:6]}.docx", content).json()["document_id"]

    stack.compose("restart", "seaweedfs")
    stack.wait_healthy("seaweedfs")

    got = stack.wait_until(
        lambda: (
            (r := call(stack, "GET", f"/rag/documents/{doc}/versions/1/file")).status_code == 200
            and r
        ),
        timeout=60,
        interval=2,
        what="the original to be downloadable again",
    )
    assert got.content == content


def test_purge_erases_the_document_and_its_original(healthy) -> None:
    stack = healthy
    content = docx(f"Temporary notice {uuid.uuid4()}.")
    doc = upload(stack, f"notice-{uuid.uuid4().hex[:6]}.docx", content).json()["document_id"]
    key = f"blobs/{TENANT}/{hashlib.sha256(content).hexdigest()}"
    assert stored(stack, key)

    assert call(stack, "DELETE", f"/rag/documents/{doc}").status_code == 204
    assert stored(stack, key), "a delete keeps history and the original"
    assert call(stack, "POST", f"/rag/documents/{doc}/purge").status_code == 204

    assert not stored(stack, key)
    assert call(stack, "GET", f"/rag/documents/{doc}/versions").status_code == 404
