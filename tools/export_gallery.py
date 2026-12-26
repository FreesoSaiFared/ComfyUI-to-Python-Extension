"""Export a private static experiment gallery from the evidence database."""

import argparse
import json
from comfyui_to_python.experiments.gallery import build_gallery


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument(
        "--local", action="append", default=[], help="evidence:id=/local/image.png"
    )
    args = parser.parse_args()
    print(
        json.dumps(
            build_gallery(args.db, args.out, dict(x.split("=", 1) for x in args.local)),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
