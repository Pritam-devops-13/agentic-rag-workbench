"""Build and version QA evaluation datasets.

Usage:
    python scripts/build_dataset.py                    # process latest raw version
    python scripts/build_dataset.py --version v1       # process specific version
    python scripts/build_dataset.py --bump             # create next version from current
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

RAW_DIR = Path(__file__).parent.parent / "data" / "raw"
PROCESSED_DIR = Path(__file__).parent.parent / "data" / "processed"

REQUIRED_FIELDS = {"id", "version", "question", "expected_answer", "category", "difficulty"}
VALID_DIFFICULTIES = {"easy", "medium", "hard"}


# ── helpers ───────────────────────────────────────────────────────────────────

def _latest_version(directory: Path, stem_prefix: str = "qa_dataset") -> str | None:
    versions = [
        re.search(r"(v\d+)", p.stem)
        for p in directory.glob(f"{stem_prefix}_*.jsonl")
    ]
    tags = sorted([m.group(1) for m in versions if m], key=lambda v: int(v[1:]))
    return tags[-1] if tags else None


def _next_version(version: str) -> str:
    num = int(version.lstrip("v"))
    return f"v{num + 1}"


def _load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _load_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _validate(records: list[dict]) -> list[str]:
    errors: list[str] = []
    seen_ids: set[str] = set()
    for i, r in enumerate(records):
        missing = REQUIRED_FIELDS - r.keys()
        if missing:
            errors.append(f"Row {i}: missing fields {missing}")
        if r.get("difficulty") not in VALID_DIFFICULTIES:
            errors.append(f"Row {i} id={r.get('id')}: invalid difficulty '{r.get('difficulty')}'")
        if r.get("id") in seen_ids:
            errors.append(f"Row {i}: duplicate id '{r.get('id')}'")
        seen_ids.add(r.get("id", ""))
    return errors


def _enrich(record: dict) -> dict:
    r = dict(record)
    r["question_word_count"] = len(r.get("question", "").split())
    r["answer_word_count"] = len(r.get("expected_answer", "").split())
    return r


def _write_jsonl(records: list[dict], path: Path) -> None:
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def _write_csv(records: list[dict], path: Path) -> None:
    if not records:
        return
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(records[0].keys()))
        writer.writeheader()
        writer.writerows(records)


# ── commands ──────────────────────────────────────────────────────────────────

def process(version: str) -> None:
    raw_path = RAW_DIR / f"qa_dataset_{version}.jsonl"
    if not raw_path.exists():
        # fall back to CSV
        raw_path = RAW_DIR / f"qa_dataset_{version}.csv"
        if not raw_path.exists():
            print(f"[error] No raw dataset found for {version} in {RAW_DIR}")
            sys.exit(1)
        records = _load_csv(raw_path)
    else:
        records = _load_jsonl(raw_path)

    errors = _validate(records)
    if errors:
        print("[error] Validation failed:")
        for e in errors:
            print(f"  {e}")
        sys.exit(1)

    enriched = [_enrich(r) for r in records]

    out_jsonl = PROCESSED_DIR / f"qa_dataset_{version}.jsonl"
    out_csv = PROCESSED_DIR / f"qa_dataset_{version}.csv"
    _write_jsonl(enriched, out_jsonl)
    _write_csv(enriched, out_csv)

    print(f"[ok] Processed {len(enriched)} records → {out_jsonl.name}, {out_csv.name}")
    _print_summary(enriched, version)


def bump(source_version: str) -> None:
    src = PROCESSED_DIR / f"qa_dataset_{source_version}.jsonl"
    if not src.exists():
        print(f"[error] Processed {source_version} not found. Run --version first.")
        sys.exit(1)

    new_version = _next_version(source_version)
    records = _load_jsonl(src)
    for r in records:
        r["version"] = new_version

    out_jsonl = RAW_DIR / f"qa_dataset_{new_version}.jsonl"
    out_csv = RAW_DIR / f"qa_dataset_{new_version}.csv"
    _write_jsonl(records, out_jsonl)
    _write_csv(records, out_csv)

    print(f"[ok] Bumped {source_version} → {new_version}: {out_jsonl.name}, {out_csv.name}")
    print("     Edit the raw files, then run: python scripts/build_dataset.py --version", new_version)


def _print_summary(records: list[dict], version: str) -> None:
    from collections import Counter
    cats = Counter(r.get("category", "?") for r in records)
    diffs = Counter(r.get("difficulty", "?") for r in records)
    print(f"\n  version   : {version}")
    print(f"  total     : {len(records)}")
    print(f"  categories: {dict(cats)}")
    print(f"  difficulty: {dict(diffs)}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Build versioned QA evaluation datasets.")
    parser.add_argument("--version", default=None, help="Dataset version to process (e.g. v1)")
    parser.add_argument("--bump", action="store_true", help="Create next version from current latest")
    args = parser.parse_args()

    if args.bump:
        latest = _latest_version(PROCESSED_DIR)
        if not latest:
            latest = _latest_version(RAW_DIR)
        if not latest:
            print("[error] No existing dataset found to bump from.")
            sys.exit(1)
        bump(latest)
    else:
        version = args.version or _latest_version(RAW_DIR) or "v1"
        process(version)


if __name__ == "__main__":
    main()
