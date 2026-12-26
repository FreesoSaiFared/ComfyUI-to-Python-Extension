"""Run from exporter checkout: python -m tools.ingest_evidence ..."""

import argparse
import json
import sqlite3

from comfyui_to_python.experiments.ingest import (
    CoordinatorReader,
    direct_png,
    record_evidence,
)

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--db", required=True, help="Separate experiment database")
sub = parser.add_subparsers(dest="source", required=True)
managed = sub.add_parser("job")
managed.add_argument("job_id")
local = sub.add_parser("png")
local.add_argument("path")
local.add_argument("--benchmark")
local.add_argument("--node")
local.add_argument("--batch", type=int, default=0)

if __name__ == "__main__":
    args = parser.parse_args()
    records = (
        CoordinatorReader().completed(args.job_id)
        if args.source == "job"
        else [direct_png(args.path, args.benchmark, args.node, args.batch)]
    )
    # Open only after all external evidence has passed verification.
    with sqlite3.connect(args.db) as db:
        db.execute("PRAGMA journal_mode=WAL")
        result = [
            {
                "id": record_evidence(db, r),
                "artifact_id": r["artifact_id"],
                "source": r["source"],
                "verification": r["verification"],
                "promotion_source": r["promotion_source"],
            }
            for r in records
        ]
    print(json.dumps(result, indent=2))
