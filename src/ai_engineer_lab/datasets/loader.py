"""Load dataset + prompt combos with reproducible lineage tracking."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import ai_engineer_lab.prompts.registry as registry
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.prompts.registry import PromptTemplate

DATASET_VERSION_PATTERN = r"^[A-Za-z0-9_-]+$"
_VERSION_RE = re.compile(DATASET_VERSION_PATTERN)


def validate_dataset_version(dataset_version: str) -> str:
    """Reject path traversal or unexpected characters in a dataset version identifier."""
    if not isinstance(dataset_version, str) or not _VERSION_RE.fullmatch(dataset_version):
        raise ValueError(
            f"Invalid dataset version {dataset_version!r}; expected letters, digits, '_' or '-'."
        )
    return dataset_version


@dataclass(frozen=True)
class DatasetRecord:
    """Single QA pair from the dataset."""
    id: str
    version: str
    question: str
    expected_answer: str
    category: str
    difficulty: str
    question_word_count: int = 0
    answer_word_count: int = 0

    @classmethod
    def from_dict(cls, data: dict) -> DatasetRecord:
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass(frozen=True)
class ComboMetadata:
    """Lineage metadata for a prompt + dataset combo."""
    prompt_name: str
    prompt_description: str
    prompt_variables: list[str]
    dataset_version: str
    dataset_path: str
    num_records: int
    categories: dict[str, int]
    difficulties: dict[str, int]

    def to_dict(self) -> dict:
        return {
            "prompt_name": self.prompt_name,
            "prompt_description": self.prompt_description,
            "prompt_variables": self.prompt_variables,
            "dataset_version": self.dataset_version,
            "num_records": self.num_records,
            "categories": self.categories,
            "difficulties": self.difficulties,
        }


@dataclass(frozen=True)
class DatasetPromptCombo:
    """Prompt + dataset pairing with lineage metadata."""
    prompt_template: PromptTemplate
    records: list[DatasetRecord]
    metadata: ComboMetadata

    def __len__(self) -> int:
        return len(self.records)

    def filter_by_category(self, category: str) -> list[DatasetRecord]:
        """Get records in a specific category."""
        return [r for r in self.records if r.category == category]

    def filter_by_difficulty(self, difficulty: str) -> list[DatasetRecord]:
        """Get records at a specific difficulty level."""
        return [r for r in self.records if r.difficulty == difficulty]


# ── API ───────────────────────────────────────────────────────────────────────

def load_dataset_records(dataset_version: str) -> tuple[Path, list[DatasetRecord]]:
    """Read the packaged QA file independently of any prompt registry workspace."""
    validate_dataset_version(dataset_version)
    dataset_path = get_settings().data_dir / "processed" / f"qa_dataset_{dataset_version}.jsonl"
    if not dataset_path.exists():
        raise FileNotFoundError(f"Dataset {dataset_version} not found at {dataset_path}")
    records_raw = [json.loads(line) for line in dataset_path.read_text().splitlines() if line.strip()]
    return dataset_path, [DatasetRecord.from_dict(r) for r in records_raw]


def load_combo(prompt_name: str, dataset_version: str) -> DatasetPromptCombo:
    """Load a prompt + dataset combo with lineage.

    Args:
        prompt_name: Name of prompt template (e.g. 'qa', 'classify')
        dataset_version: Dataset version (e.g. 'v1', 'v2')

    Returns:
        DatasetPromptCombo with prompt, records, and metadata

    Raises:
        KeyError: prompt not found in registry
        FileNotFoundError: dataset version not found
    """
    # Load prompt
    try:
        prompt = registry.get(prompt_name)
    except KeyError as e:
        raise KeyError(f"Prompt '{prompt_name}' not found. Available: {', '.join(registry.list_all())}") from e

    # Load dataset
    dataset_path, records = load_dataset_records(dataset_version)

    # Build metadata
    categories = Counter(r.category for r in records)
    difficulties = Counter(r.difficulty for r in records)

    metadata = ComboMetadata(
        prompt_name=prompt.name,
        prompt_description=prompt.description,
        prompt_variables=prompt.variables,
        dataset_version=dataset_version,
        dataset_path=str(dataset_path),
        num_records=len(records),
        categories=dict(categories),
        difficulties=dict(difficulties),
    )

    return DatasetPromptCombo(
        prompt_template=prompt,
        records=records,
        metadata=metadata,
    )


def list_available_datasets() -> list[str]:
    """List available dataset versions in processed/."""
    processed_dir = get_settings().data_dir / "processed"
    if not processed_dir.exists():
        return []
    versions = sorted(
        p.stem.removeprefix("qa_dataset_")
        for p in processed_dir.glob("qa_dataset_*.jsonl")
    )
    return versions
