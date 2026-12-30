"""Where the original bytes of every document version are kept: an S3-compatible store (SeaweedFS).

Content-addressed and write-once: an original is stored at ``blobs/<tenant>/<sha256>`` with a conditional put
(``If-None-Match: *``), so the same bytes are stored once however often they are uploaded, a retry after a crash
is harmless, and a stored object is never overwritten (an unconditional re-put on SeaweedFS replaces the stored
metadata, measured on 4.48). The store verifies the SHA-256 we send (``BadDigest`` otherwise), so what is stored is
what was uploaded.

PostgreSQL records which versions use which key; ``TenantPgVectorStore.purge_document`` says when a key is no
longer used by anything and may be deleted.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import logging
from pathlib import Path
from typing import Any, Protocol

from ai_engineer_lab.core.config import Settings

logger = logging.getLogger(__name__)


class BlobStoreUnavailable(RuntimeError):
    """The store could not be reached or failed: worth trying again (a job retries, a request answers 503)."""


class BlobIntegrityError(RuntimeError):
    """The store holds (or received) different bytes than expected. Never retried silently."""


class BlobStore(Protocol):
    def put(
        self,
        *,
        tenant_id: str,
        content_sha256: str,
        content: bytes,
        content_type: str,
        folder: str | None = None,
        filename: str | None = None,
    ) -> str:
        """Store ``content`` (if not already there) and return its key. ``folder`` (a workspace's uploads folder,
        see ``workspace_folders``) puts it under ``<folder>/<sha256>/<filename>``; without one the key is the legacy
        ``blobs/<tenant>/<sha256>``, which every document stored before workspaces keeps."""
        ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None: ...


def blob_key(
    tenant_id: str,
    content_sha256: str,
    folder: str | None = None,
    filename: str | None = None,
) -> str:
    """Still content-addressed: the same bytes under the same name in the same folder are one object."""
    if (
        not tenant_id
        or "/" in tenant_id
        or "\\" in tenant_id
        or "\0" in tenant_id
        or tenant_id in {".", ".."}
    ):
        raise ValueError("invalid tenant_id for blob key")
    if folder:
        raw_name = filename or content_sha256
        safe_name = Path(raw_name.replace("\\", "/")).name
        if not safe_name or safe_name in {".", ".."} or "\0" in safe_name:
            raise BlobIntegrityError("invalid filename for blob key")
        return f"{folder.strip('/')}/{content_sha256}/{safe_name}"
    return f"blobs/{tenant_id}/{content_sha256}"


class S3BlobStore:
    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def put(
        self,
        *,
        tenant_id: str,
        content_sha256: str,
        content: bytes,
        content_type: str,
        folder: str | None = None,
        filename: str | None = None,
    ) -> str:
        from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-untyped]

        key = blob_key(tenant_id, content_sha256, folder, filename)
        try:
            checksum = base64.b64encode(bytes.fromhex(content_sha256)).decode()
        except ValueError as exc:
            raise BlobIntegrityError("content_sha256 must be valid hexadecimal") from exc
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType=content_type,
                ChecksumSHA256=checksum,
                Metadata={"sha256": content_sha256},
                IfNoneMatch="*",
            )
            return key
        except ClientError as exc:
            code = _code(exc)
            if code in ("PreconditionFailed", "412"):
                return self._verify_existing(key, len(content))
            if code in ("BadDigest", "XAmzContentSHA256Mismatch", "InvalidDigest"):
                raise BlobIntegrityError(
                    f"the store rejected {key}: content does not match its SHA-256"
                ) from exc
            raise BlobStoreUnavailable(f"storing the original failed ({code})") from exc
        except BotoCoreError as exc:
            raise BlobStoreUnavailable(
                f"document storage unreachable ({type(exc).__name__})"
            ) from exc

    def _verify_existing(self, key: str, size: int) -> str:
        """The key is content-addressed, so an existing object must be these bytes; check the size cheaply."""
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            head = self._client.head_object(Bucket=self._bucket, Key=key)
        except (ClientError, BotoCoreError) as exc:
            raise BlobStoreUnavailable(
                f"checking the stored original failed ({_code(exc)})"
            ) from exc
        if int(head.get("ContentLength", -1)) != size:
            raise BlobIntegrityError(f"{key} exists with a different size than the upload")
        return key

    def get(self, key: str) -> bytes:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            with contextlib.closing(response["Body"]) as body:
                return bytes(body.read())
        except ClientError as exc:
            if _code(exc) in ("NoSuchKey", "404", "NotFound"):
                raise KeyError(key) from exc
            raise BlobStoreUnavailable(f"reading the original failed ({_code(exc)})") from exc
        except BotoCoreError as exc:
            raise BlobStoreUnavailable(
                f"document storage unreachable ({type(exc).__name__})"
            ) from exc

    def delete(self, key: str) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self._client.delete_object(
                Bucket=self._bucket, Key=key
            )  # idempotent: a missing key is fine
        except (ClientError, BotoCoreError) as exc:
            raise BlobStoreUnavailable(f"deleting the original failed ({_code(exc)})") from exc


def _code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error") or {}
        return str(
            error.get("Code") or response.get("ResponseMetadata", {}).get("HTTPStatusCode", "?")
        )
    return type(exc).__name__


def s3_client_from_settings(settings: Settings) -> Any:
    """A boto3 S3 client for the document store (path-style addressing, bounded timeouts, standard retries)."""
    import boto3  # type: ignore[import-untyped]
    from botocore.config import Config  # type: ignore[import-untyped]

    secret = settings.document_storage_secret_key
    return boto3.client(
        "s3",
        endpoint_url=settings.document_storage_endpoint,
        aws_access_key_id=settings.document_storage_access_key,
        aws_secret_access_key=secret.get_secret_value() if secret else None,
        region_name=settings.document_storage_region,
        config=Config(
            s3={"addressing_style": "path"},
            connect_timeout=settings.document_storage_timeout_seconds,
            read_timeout=settings.document_storage_timeout_seconds,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def blob_store_from_settings(settings: Settings) -> BlobStore | None:
    """The configured store, or None when keeping originals is switched off."""
    if not settings.document_storage_enabled:
        return None
    return S3BlobStore(s3_client_from_settings(settings), settings.document_storage_bucket)


@functools.lru_cache(maxsize=1)
def default_blob_store() -> BlobStore | None:
    """One client per process (creating a boto3 client costs tens of milliseconds)."""
    from ai_engineer_lab.core.config import get_settings

    return blob_store_from_settings(get_settings())
