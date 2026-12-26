"""Associate an execution receipt and verified image with an experiment configuration."""

import argparse
import json
from comfyui_to_python.experiments.lineage import Lineage
from comfyui_to_python.experiments.reconcile import reconcile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("evidence")
    parser.add_argument("--image", required=True)
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--script", required=True)
    parser.add_argument("--node", required=True)
    parser.add_argument("--batch-index", type=int, default=0)
    parser.add_argument("--iteration", type=int, default=0)
    parser.add_argument(
        "--parent",
        action="append",
        default=[],
        help="Explicit parent script; supply complete chain",
    )
    args = parser.parse_args()
    store = Lineage(args.db)
    try:
        print(
            json.dumps(
                reconcile(
                    store,
                    args.evidence,
                    args.image,
                    args.receipt,
                    args.script,
                    node_id=args.node,
                    batch_index=args.batch_index,
                    iteration=args.iteration,
                    parents=args.parent,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
    finally:
        store.close()


if __name__ == "__main__":
    main()
