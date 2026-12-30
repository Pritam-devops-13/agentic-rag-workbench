"""A short, readable title for a new conversation, written by the model (docs/chat_history.md).

Best effort by design: a title is a nicety, so every failure (a slow or unavailable model, an empty or odd reply)
returns ``None`` and the conversation simply keeps the title it started with, its opening question.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ai_engineer_lab.clients.llm import get_llm_client
from ai_engineer_lab.core.config import Settings

logger = logging.getLogger(__name__)

INSTRUCTION = (
    "You write titles for chat conversations. Reply with the title only: 2 to 6 words, in the same language as the "
    "user's message, no quotes, no markdown and no final punctuation. Name the topic; do not answer the question."
)
EXCERPT_CHARS = 600
MAX_WORDS = 10
MAX_CHARS = 60
TIMEOUT_SECONDS = 10.0


def clean_title(raw: str | None) -> str | None:
    """The model's reply as a title, or None when it is not usable as one."""
    if not raw:
        return None
    line = next((part.strip() for part in raw.strip().splitlines() if part.strip()), "")
    # The dash and quotes below are the typographic ones a model writes, which is why they are in a string at all.
    line = re.sub(r"^(?:title|conversation title)\s*[:\-–]\s*", "", line, flags=re.IGNORECASE)  # noqa: RUF001
    line = line.strip().strip("\"'`“”‘’*#_ ").rstrip(".!?:;,… ")  # noqa: RUF001
    line = " ".join(line.split())
    if not line or len(line) > MAX_CHARS or len(line.split()) > MAX_WORDS:
        return None
    return line[0].upper() + line[1:]


def generate_title(
    question: str, answer: str, settings: Settings, *, client: Any | None = None
) -> str | None:
    """Ask the model for a title for this first exchange. Never raises."""
    try:
        llm = client or get_llm_client(settings)
        response = llm.chat.completions.create(
            model=settings.chat_title_model or settings.llm_model,
            messages=[
                {"role": "system", "content": INSTRUCTION},
                {
                    "role": "user",
                    "content": f"User: {question[:EXCERPT_CHARS]}\n\nAssistant: {answer[:EXCERPT_CHARS]}",
                },
            ],
            max_tokens=24,
            temperature=0.2,
            timeout=TIMEOUT_SECONDS,
        )
        if not response.choices:
            return None
        return clean_title(response.choices[0].message.content)
    except Exception as exc:
        logger.warning("conversation title not generated: %s", type(exc).__name__)
        return None
