"""Print recommendations without changing experiment or renderer state."""

import argparse
import json
import sqlite3
from pathlib import Path

from comfyui_to_python.experiments.lineage import Lineage
from comfyui_to_python.experiments.recommend import recommend


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("source")
    parser.add_argument("target")
    parser.add_argument("--limit", type=int, default=12)
    args = parser.parse_args()
    # Do not call Lineage.__init__: it creates tables and changes journal mode.
    db = sqlite3.connect(Path(args.db).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    store = Lineage.__new__(Lineage)
    store.db = db
    try:
        print(
            json.dumps(recommend(store, args.source, args.target, args.limit), indent=2)
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
