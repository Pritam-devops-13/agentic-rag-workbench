"""Check the async-jobs tables for inconsistencies (an operator tool; reads only).

    python scripts/audit_jobs.py                  # uses the POSTGRES_* settings of the environment
    python scripts/audit_jobs.py --dsn postgresql://user:pw@host:5432/db

Exit status 0 when consistent, 1 and one line per problem otherwise.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.jobs.audit import audit, summary
from ai_engineer_lab.jobs.repository import ConnectingDatabase


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dsn", help="PostgreSQL connection string (default: from the environment)"
    )
    parser.add_argument(
        "--grace", type=float, default=120.0, help="seconds an in-flight gap may last"
    )
    args = parser.parse_args()

    database = ConnectingDatabase(args.dsn or get_settings().postgres_tracking_uri)
    print("jobs by state:", summary(database))
    problems = audit(database, grace_seconds=args.grace)
    for line in problems:
        print("PROBLEM:", line)
    print("consistent" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
