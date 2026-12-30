"""The S3 blob store's contract, against a fake client (the real SeaweedFS is exercised in tests/chaos)."""

from __future__ import annotations

import base64
import hashlib

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.rag.blob_store import (
    BlobIntegrityError,
    BlobStoreUnavailable,
    S3BlobStore,
    blob_store_from_settings,
)

pytestmark = pytest.mark.unit

DATA = b"%PDF fee structure"
SHA = hashlib.sha256(DATA).hexdigest()


def error(code: str, status: int = 400) -> ClientError:
    return ClientError(
        {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "op"
    )


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[dict] = []
        self.fail_with: Exception | None = None

    def put_object(self, **kw):
        self.puts.append(kw)
        if self.fail_with:
            raise self.fail_with
        if kw.get("IfNoneMatch") == "*" and kw["Key"] in self.objects:
            raise error("PreconditionFailed", 412)
        self.objects[kw["Key"]] = kw["Body"]
        return {"ETag": "x"}

    def head_object(self, **kw):
        if kw["Key"] not in self.objects:
            raise error("404", 404)
        return {"ContentLength": len(self.objects[kw["Key"]])}

    def get_object(self, **kw):
        if self.fail_with:
            raise self.fail_with
        if kw["Key"] not in self.objects:
            raise error("NoSuchKey", 404)
        body = self.objects[kw["Key"]]
        return {"Body": type("B", (), {"read": lambda self: body})()}

    def delete_object(self, **kw):
        self.objects.pop(kw["Key"], None)


def store(client=None):
    return S3BlobStore(client or FakeS3(), "documents")


def test_originals_are_content_addressed_write_once_and_checksummed() -> None:
    client = FakeS3()

    key = store(client).put(
        tenant_id="org_a", content_sha256=SHA, content=DATA, content_type="application/pdf"
    )

    assert key == f"blobs/org_a/{SHA}"
    (put,) = client.puts
    assert put["IfNoneMatch"] == "*", (
        "never overwrite: an unconditional re-put replaces SeaweedFS's metadata"
    )
    assert base64.b64decode(put["ChecksumSHA256"]).hex() == SHA, (
        "the store verifies the bytes it receives"
    )


def test_storing_the_same_bytes_again_is_harmless() -> None:
    client = FakeS3()
    s = store(client)
    first = s.put(tenant_id="org_a", content_sha256=SHA, content=DATA, content_type="x")
    assert s.put(tenant_id="org_a", content_sha256=SHA, content=DATA, content_type="x") == first
    assert client.objects == {first: DATA}


def test_an_existing_object_of_another_size_is_an_integrity_error_not_a_success() -> None:
    client = FakeS3()
    client.objects[f"blobs/org_a/{SHA}"] = b"something else"
    with pytest.raises(BlobIntegrityError):
        store(client).put(tenant_id="org_a", content_sha256=SHA, content=DATA, content_type="x")


def test_a_rejected_checksum_is_an_integrity_error() -> None:
    client = FakeS3()
    client.fail_with = error("BadDigest")
    with pytest.raises(BlobIntegrityError):
        store(client).put(tenant_id="org_a", content_sha256=SHA, content=DATA, content_type="x")


@pytest.mark.parametrize(
    "failure",
    [
        error("InternalError", 500),
        error("ServiceUnavailable", 503),
        EndpointConnectionError(endpoint_url="x"),
    ],
)
def test_an_unreachable_or_failing_store_is_unavailable_so_jobs_retry_and_requests_say_503(
    failure,
) -> None:
    client = FakeS3()
    client.fail_with = failure
    with pytest.raises(BlobStoreUnavailable):
        store(client).put(tenant_id="org_a", content_sha256=SHA, content=DATA, content_type="x")
    with pytest.raises(BlobStoreUnavailable):
        store(client).get(f"blobs/org_a/{SHA}")


def test_reading_a_missing_original_is_a_key_error_and_deleting_one_is_fine() -> None:
    s = store()
    with pytest.raises(KeyError):
        s.get("blobs/org_a/missing")
    s.delete("blobs/org_a/missing")


def test_the_unavailable_error_is_retried_by_jobs() -> None:
    from ai_engineer_lab.jobs.errors import ErrorClass, classify

    assert classify(BlobStoreUnavailable("down")).error_class is ErrorClass.TRANSIENT


def test_storage_is_off_by_default_and_needs_both_keys_when_on(monkeypatch) -> None:
    # The settings loader reads the developer's real .env into the environment, which may hold real storage keys.
    for name in (
        "DOCUMENT_STORAGE_ENABLED",
        "DOCUMENT_STORAGE_ACCESS_KEY",
        "DOCUMENT_STORAGE_SECRET_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    assert blob_store_from_settings(Settings(_env_file=None)) is None
    with pytest.raises(ValueError, match="DOCUMENT_STORAGE_ACCESS_KEY"):
        Settings(_env_file=None, document_storage_enabled=True, document_storage_access_key="k")
    on = Settings(
        _env_file=None,
        document_storage_enabled=True,
        document_storage_access_key="k",
        document_storage_secret_key="s",
    )
    assert isinstance(blob_store_from_settings(on), S3BlobStore)


def test_an_original_in_a_workspace_folder_keeps_its_name_and_stays_content_addressed() -> None:
    client = FakeS3()
    folder = "workspaces/org_a/p1/uploads"

    key = store(client).put(
        tenant_id="org_a",
        content_sha256=SHA,
        content=DATA,
        content_type="application/pdf",
        folder=folder,
        filename="fees.pdf",
    )

    assert key == f"{folder}/{SHA}/fees.pdf"
    (put,) = client.puts
    assert put["IfNoneMatch"] == "*"  # still never overwritten
    assert base64.b64decode(put["ChecksumSHA256"]).hex() == SHA
    # The same bytes and name again are the same object; a different name is another one.
    assert (
        store(client).put(
            tenant_id="org_a",
            content_sha256=SHA,
            content=DATA,
            content_type="x",
            folder=folder,
            filename="fees.pdf",
        )
        == key
    )
    other = store(client).put(
        tenant_id="org_a",
        content_sha256=SHA,
        content=DATA,
        content_type="x",
        folder=folder,
        filename="copy.pdf",
    )
    assert other == f"{folder}/{SHA}/copy.pdf" and len(client.objects) == 2


def test_without_a_folder_the_legacy_key_is_used_so_old_originals_still_resolve() -> None:
    from ai_engineer_lab.rag.blob_store import blob_key

    assert blob_key("org_a", SHA) == f"blobs/org_a/{SHA}"
    assert blob_key("org_a", SHA, None, "fees.pdf") == f"blobs/org_a/{SHA}"
    assert blob_key("org_a", SHA, "workspaces/org_a/p1/uploads/", None) == (
        f"workspaces/org_a/p1/uploads/{SHA}/{SHA}"
    )
