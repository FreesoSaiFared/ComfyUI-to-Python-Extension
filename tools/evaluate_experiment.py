"""Prepare and record evaluations without sending images to external services."""

import argparse
import json
import sqlite3
from pathlib import Path

from comfyui_to_python.experiments.evaluation import (
    initialize,
    blind_task,
    informed_task,
    submit,
)


from comfyui_to_python.experiments.evaluation_handoff import prepare_selection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    blind = sub.add_parser("blind")
    blind.add_argument("left")
    blind.add_argument("right")
    blind.add_argument("--objective", required=True)
    blind.add_argument("--out", required=True)
    blind.add_argument(
        "--local", action="append", default=[], help="evidence:id=/local/image.png"
    )
    selected = sub.add_parser("from-gallery")
    selected.add_argument("selection")
    selected.add_argument("--gallery", required=True)
    selected.add_argument("--out", required=True)
    informed = sub.add_parser("inform")
    informed.add_argument("task")
    informed.add_argument("--out", required=True)
    add = sub.add_parser("submit")
    add.add_argument("task")
    add.add_argument("--evaluator", required=True)
    add.add_argument("--response", required=True)
    args = parser.parse_args()
    with sqlite3.connect(args.db) as db:
        initialize(db)
        if args.action == "blind":
            key = blind_task(
                db,
                args.left,
                args.right,
                args.objective,
                args.out,
                local_files=dict(x.split("=", 1) for x in args.local),
            )
        elif args.action == "from-gallery":
            key = prepare_selection(
                db, json.loads(Path(args.selection).read_text()), args.gallery, args.out
            )
        elif args.action == "inform":
            key = informed_task(db, args.task, args.out)
        else:
            key = submit(
                db,
                args.task,
                args.evaluator,
                json.loads(Path(args.response).read_text()),
            )
    print(key)


if __name__ == "__main__":
    main()
