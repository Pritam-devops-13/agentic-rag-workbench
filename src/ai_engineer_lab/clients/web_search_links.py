"""URL sanitization, citation DTOs, and link neutralization for web-searched answers."""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ai_engineer_lab.core.guardrail_metrics import WEB_LINKS_REMOVED

logger = logging.getLogger(__name__)

MAX_SOURCES = 12  # more links than a person will read
MAX_RETURNED = 50  # the pages a search returned, kept for the record


@dataclass(frozen=True)
class Source:
    """A page an answer cites."""

    title: str
    url: str

    def as_dict(self) -> dict[str, str]:
        return {"title": self.title, "url": self.url}


@dataclass
class WebAnswer:
    text: str
    sources: list[Source] = field(default_factory=list)
    searches: int = 0
    failed_searches: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str | None = None
    queries: list[str] = field(default_factory=list)
    returned: list[Source] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def outcome(self) -> str:
        """How the call went, for metrics: ``ok``, ``search_failed``, or ``no_search``."""
        if self.search_failed:
            return "search_failed"
        return "ok" if self.searches else "no_search"

    @property
    def search_failed(self) -> bool:
        """It tried to search and none of it worked: the answer is from the model's own knowledge."""
        return self.failed_searches > 0 and self.searches == 0


def _safe_url(url: Any) -> str | None:
    """Return the trimmed URL only when it is plain http/https with a host."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return url.strip()


def _clean_url(url: str) -> str:
    """Strip OpenAI's ``utm_source=openai`` tracking parameter."""
    if "utm_source=openai" not in url:
        return url
    url = re.sub(r"\?utm_source=openai&", "?", url)
    url = re.sub(r"&utm_source=openai(?=&|#|$)", "", url)
    return re.sub(r"\?utm_source=openai(?=#|$)", "", url)


def _title_of(title: Any, url: str) -> str:
    text = title.strip() if isinstance(title, str) else ""
    return text or (urlsplit(url).hostname or url)


def _add_source(
    found: list[Source],
    seen: set[str],
    title: Any,
    url: Any,
    *,
    clean: bool = False,
    limit: int = MAX_SOURCES,
) -> None:
    address = _safe_url(url)
    if address is None:
        return
    if clean:
        address = _clean_url(address)
    if address in seen or len(found) >= limit:
        return
    seen.add(address)
    found.append(Source(_title_of(title, address), address))


_MARKDOWN_LINK = re.compile(
    r"(!?)\[([^\]\n]*)\]\(\s*<?((?:[^()\s>]|\([^()\s]*\))+)>?(?:\s+\"[^\"]*\")?\s*\)"
)


def _host(url: str) -> str:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def hosts_of(pages: Iterable[Source]) -> set[str]:
    """The sites of some pages (``www.`` taken off)."""
    return {host for page in pages if (host := _host(page.url))}


def neutralize_links(text: str, allowed_hosts: Collection[str]) -> tuple[str, int]:
    """Strip links pointing anywhere except hosts the search returned; keep link text."""
    removed = 0

    def swap(match: re.Match[str]) -> str:
        nonlocal removed
        host = _host(match.group(3))
        if host and any(
            host == allowed or host.endswith("." + allowed) for allowed in allowed_hosts
        ):
            return match.group(0)
        removed += 1
        return match.group(2)

    return _MARKDOWN_LINK.sub(swap, text), removed


def count_links_removed(source: str, removed: int, *, request_id: str = "unknown") -> None:
    """Count (and log) links taken out of a searched answer."""
    if removed <= 0:
        return
    WEB_LINKS_REMOVED.labels(source).inc(removed)
    logger.warning(
        "web search: %d link(s) to other sites taken out of an answer (%s, request %s)",
        removed,
        source,
        request_id,
    )
