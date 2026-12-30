"""Downloading the original of one version of a document: which versions can be downloaded, and how the file is named.

Every re-upload of a file with the same name is a new version of one document, and each version's original is kept in the blob
store (when there is one). These tests pin what the download says for each, without a database or an object store.
"""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from fastapi import HTTPException

from ai_engineer_lab.api.document_routes import _attachment_disposition, download_document_version
from ai_engineer_lab.authz import AuthenticatedUser
from ai_engineer_lab.rag.blob_store import BlobStoreUnavailable

USER = AuthenticatedUser("u1", "org_a", "member")


class Versions:
    """The store's versions of one document: version number -> what it holds."""

    def __init__(self, **by_version: SimpleNamespace) -> None:
        self.by_version = {int(key.removeprefix("v")): value for key, value in by_version.items()}

    def get_version(self, document_id: str, version: int) -> SimpleNamespace:
        try:
            return self.by_version[version]
        except KeyError:
            raise KeyError((document_id, version)) from None


class Blobs:
    def __init__(self, held: dict[str, bytes] | None = None, *, down: bool = False) -> None:
        self.held = held or {}
        self.down = down

    def get(self, key: str) -> bytes:
        if self.down:
            raise BlobStoreUnavailable("down")
        return self.held[key]


def version(
    filename: str = "Fee Structure.pdf", *, blob_key: str | None = "k", sha: str = "a" * 64
) -> SimpleNamespace:
    return SimpleNamespace(filename=filename, blob_key=blob_key, content_sha256=sha)


def download(store: Versions, blobs: Blobs | None, number: int):
    return download_document_version("d1", number, USER, store, blobs)


def test_each_version_downloads_its_own_bytes_not_the_latest() -> None:
    store = Versions(
        v1=version(blob_key="k1", sha="1" * 64), v2=version(blob_key="k2", sha="2" * 64)
    )
    blobs = Blobs({"k1": b"first content", "k2": b"second content"})
    first, second = download(store, blobs, 1), download(store, blobs, 2)
    assert (first.body, second.body) == (b"first content", b"second content")
    assert (
        first.headers["x-content-sha256"] == "1" * 64
    )  # the hash that told the two versions apart travels with the file
    assert second.headers["x-content-sha256"] == "2" * 64
    assert (first.headers["x-document-version"], second.headers["x-document-version"]) == ("1", "2")


def test_the_version_is_in_the_saved_name_so_two_downloads_are_not_confused() -> None:
    store = Versions(v1=version(blob_key="k1"), v2=version(blob_key="k2"))
    blobs = Blobs({"k1": b"a", "k2": b"b"})
    first = download(store, blobs, 1).headers["content-disposition"]
    second = download(store, blobs, 2).headers["content-disposition"]
    assert 'filename="Fee Structure (v1).pdf"' in first
    assert 'filename="Fee Structure (v2).pdf"' in second


def test_a_version_whose_original_was_not_kept_is_a_404_that_says_so() -> None:
    store = Versions(v1=version(blob_key=None))
    with pytest.raises(HTTPException) as caught:
        download(store, Blobs(), 1)
    assert (caught.value.status_code, caught.value.detail) == (
        404,
        "The original of this version was not kept.",
    )


def test_without_a_blob_store_no_original_is_available() -> None:
    with pytest.raises(HTTPException) as caught:
        download(Versions(v1=version()), None, 1)
    assert caught.value.status_code == 404


def test_an_original_the_store_lost_is_missing_not_a_server_error() -> None:
    with pytest.raises(HTTPException) as caught:
        download(Versions(v1=version(blob_key="gone")), Blobs({}), 1)
    assert (caught.value.status_code, caught.value.detail) == (
        404,
        "The original of this version is missing.",
    )


def test_a_store_that_is_down_is_a_503_to_try_again() -> None:
    with pytest.raises(HTTPException) as caught:
        download(Versions(v1=version()), Blobs(down=True), 1)
    assert caught.value.status_code == 503


def test_a_version_that_does_not_exist_is_a_404() -> None:
    with pytest.raises(HTTPException) as caught:
        download(Versions(v1=version()), Blobs(), 9)
    assert caught.value.status_code == 404


@pytest.mark.parametrize(
    ("filename", "saved"),
    [
        ("Fee Structure.pdf", "Fee Structure (v2).pdf"),
        ("report.final.docx", "report.final (v2).docx"),  # only the last dot starts the extension
        ("README", "README (v2)"),  # no extension
        (".hidden", ".hidden (v2)"),  # a leading dot is a name, not an extension
        (
            "C:\\Users\\me\\Fee.pdf",
            "Fee (v2).pdf",
        ),  # a path from the uploader's computer is cut to its name
        ("../../etc/passwd.pdf", "passwd (v2).pdf"),
        ("", "document (v2)"),
    ],
)
def test_the_saved_name_carries_the_version_before_the_extension(filename: str, saved: str) -> None:
    header = _attachment_disposition(filename, 2)
    assert unquote(header.split("filename*=UTF-8''")[1]) == saved


@pytest.mark.parametrize(
    "filename",
    [
        "年度报告.pdf",
        "تقرير.docx",
        "Résumé \u2013 final.pdf",
        'quo"te.pdf',
        "back\\slash.pdf",
        "line\r\nbreak.pdf",
        "tab\tname.pdf",
    ],
)
def test_the_header_is_always_one_line_of_latin_1_whatever_the_name(filename: str) -> None:
    header = _attachment_disposition(filename, 1)
    header.encode(
        "latin-1"
    )  # a header is Latin-1: a name outside it must not raise here (it raised in the response, a 500)
    assert "\r" not in header and "\n" not in header and "\t" not in header
    plain = header.split('filename="')[1].split('"; filename*=')[0]
    assert plain.isascii() and '"' not in plain and "\\" not in plain


def test_the_real_name_travels_in_utf8_for_browsers_that_read_it() -> None:
    header = _attachment_disposition("年度报告.pdf", 3)
    assert header.endswith("filename*=UTF-8''%E5%B9%B4%E5%BA%A6%E6%8A%A5%E5%91%8A%20%28v3%29.pdf")
    assert unquote(header.split("filename*=UTF-8''")[1]) == "年度报告 (v3).pdf"


def test_a_download_with_a_name_outside_latin_1_is_a_response_not_an_error() -> None:
    store = Versions(v1=version("年度报告.pdf"))
    response = download(
        store, Blobs({"k": b"x"}), 1
    )  # building the response encodes every header as Latin-1
    assert response.status_code == 200
    assert response.body == b"x"
