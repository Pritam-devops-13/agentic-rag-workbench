"""Which of the numbered passages an answer refers to.

A document question puts the retrieved passages in the prompt as ``[1]``, ``[2]``, ... and asks the model to cite the
ones it uses. Every retrieved passage is returned with the answer, so a screen can tell the passages the answer stands
on from the ones that were only searched: that is what ``cited_numbers`` reads out of the answer text.
"""

from __future__ import annotations

import re

# One bracket of source numbers: "[2]", "[1, 3]", "[1,2]", "[2-4]". Four digits at most keeps a pathological answer
# from producing a number that is expensive to read, and no real answer has that many passages.
_NUMBER = r"\d{1,4}(?:\s*[-–]\s*\d{1,4})?"  # noqa: RUF001 - models write an en dash for a range
_BRACKET = re.compile(rf"\[\s*({_NUMBER}(?:\s*[,;]\s*{_NUMBER})*)\s*\]")
_PART = re.compile(r"(\d{1,4})(?:\s*[-–]\s*(\d{1,4}))?")  # noqa: RUF001


def cited_numbers(answer: str, available: int) -> set[int]:
    """The passage numbers (1-based) that ``answer`` cites, out of ``available`` passages.

    Numbers outside ``1..available`` are ignored: a model that writes ``[9]`` after being shown five passages has
    cited nothing. A range such as ``[2-4]`` counts every passage in it.
    """
    cited: set[int] = set()
    for bracket in _BRACKET.findall(answer):
        for first, last in _PART.findall(bracket):
            low = int(first)
            high = int(last) if last else low
            cited.update(range(max(low, 1), min(high, available) + 1))
    return cited
