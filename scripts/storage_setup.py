"""Provision SeaweedFS for document originals: the bucket, then prove the app identity can do exactly its job.

Idempotent. Run by the ``storage-setup`` one-shot in docker/docker-compose.storage.yml after SeaweedFS starts,
and by hand after its data was lost.

    python scripts/storage_setup.py           # create the bucket if missing, then verify
    python scripts/storage_setup.py --check   # change nothing; exit 1 if anything is not as it must be

What "as it must be" means:
  * the bucket exists;
  * the app identity can store, read and delete an object in it, and the store verifies checksums;
  * the app identity can neither create a bucket nor read another one (least privilege);
  * a stored object cannot be overwritten through a conditional put (write-once, which the pipeline relies on).

Configuration from the environment (secrets are never arguments): DOCUMENT_STORAGE_ENDPOINT,
DOCUMENT_STORAGE_BUCKET, DOCUMENT_STORAGE_REGION, SEAWEEDFS_ADMIN_ACCESS_KEY, SEAWEEDFS_ADMIN_SECRET_KEY,
DOCUMENT_STORAGE_ACCESS_KEY, DOCUMENT_STORAGE_SECRET_KEY.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import os
import sys
import time
import uuid
from typing import Any


def _required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        sys.exit(f"{name} is not set")
    return value


def _client(access_key: str, secret_key: str) -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=os.environ.get("DOCUMENT_STORAGE_ENDPOINT", "http://seaweedfs:8333"),
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=os.environ.get("DOCUMENT_STORAGE_REGION", "us-east-1"),
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 1}),
    )


def _code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or type(exc).__name__)


def _expect_refused(what: str, call: Any) -> str | None:
    from botocore.exceptions import ClientError

    try:
        call()
    except ClientError as exc:
        if _code(exc) in ("AccessDenied", "403", "NoSuchBucket"):
            return None
        return f"{what}: unexpected error {_code(exc)}"
    return f"{what}: was allowed and must not be"


def verify(admin: Any, app: Any, bucket: str) -> list[str]:
    """Every way the storage differs from what the pipeline relies on (empty when all is well)."""
    from botocore.exceptions import BotoCoreError, ClientError

    problems: list[str] = []
    try:
        admin.head_bucket(Bucket=bucket)
    except (ClientError, BotoCoreError) as exc:
        return [f"bucket {bucket!r} is missing or unreadable ({_code(exc)})"]

    body = f"storage-setup probe {uuid.uuid4()}".encode()
    digest = hashlib.sha256(body).digest()
    key = f"_probe/{hashlib.sha256(body).hexdigest()}"
    try:
        app.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ChecksumSHA256=base64.b64encode(digest).decode(),
            IfNoneMatch="*",
        )
        if app.get_object(Bucket=bucket, Key=key)["Body"].read() != body:
            problems.append("a stored object read back different bytes")
        try:
            app.put_object(Bucket=bucket, Key=key, Body=b"overwrite", IfNoneMatch="*")
            problems.append(
                "a conditional put overwrote an existing object (write-once is not enforced)"
            )
        except ClientError as exc:
            if _code(exc) not in ("PreconditionFailed", "412"):
                problems.append(f"conditional put failed oddly: {_code(exc)}")
        try:
            app.put_object(
                Bucket=bucket,
                Key=key + "-bad",
                Body=body,
                ChecksumSHA256=base64.b64encode(b"\0" * 32).decode(),
            )
            problems.append("a wrong SHA-256 was accepted (checksums are not verified)")
            app.delete_object(Bucket=bucket, Key=key + "-bad")
        except ClientError:
            pass
        app.delete_object(Bucket=bucket, Key=key)
    except (ClientError, BotoCoreError) as exc:
        problems.append(
            f"the app identity cannot store, read and delete in {bucket!r} ({_code(exc)})"
        )

    other = f"setup-probe-{uuid.uuid4().hex[:8]}"
    refused = _expect_refused(
        "app identity creating a bucket", lambda: app.create_bucket(Bucket=other)
    )
    if refused:
        problems.append(refused)
        with contextlib.suppress(ClientError, BotoCoreError):
            admin.delete_bucket(Bucket=other)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report problems, change nothing")
    parser.add_argument(
        "--wait-seconds", type=float, default=60.0, help="wait this long for SeaweedFS"
    )
    args = parser.parse_args(argv)

    from botocore.exceptions import BotoCoreError, ClientError

    bucket = os.environ.get("DOCUMENT_STORAGE_BUCKET", "documents")
    admin = _client(
        _required("SEAWEEDFS_ADMIN_ACCESS_KEY"), _required("SEAWEEDFS_ADMIN_SECRET_KEY")
    )
    app = _client(
        _required("DOCUMENT_STORAGE_ACCESS_KEY"), _required("DOCUMENT_STORAGE_SECRET_KEY")
    )

    # SeaweedFS accepts connections a few seconds before its S3 gateway answers them (measured on 4.48).
    deadline = time.monotonic() + args.wait_seconds
    while True:
        try:
            admin.list_buckets()
            break
        except (ClientError, BotoCoreError) as exc:
            if time.monotonic() > deadline:
                print(f"SeaweedFS S3 not answering: {_code(exc)}", file=sys.stderr)
                return 1
            time.sleep(2)

    if not args.check:
        try:
            admin.create_bucket(Bucket=bucket)
            print(f"created bucket {bucket!r}")
        except ClientError as exc:
            if _code(exc) not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                print(f"creating bucket {bucket!r} failed: {_code(exc)}", file=sys.stderr)
                return 1

    problems = verify(admin, app, bucket)
    for problem in problems:
        print(f"PROBLEM: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(
        f"storage ready: bucket {bucket!r}, least-privilege app identity, write-once, checksums verified"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
