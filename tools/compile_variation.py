"""Compile a target API graph or configuration into a standalone script patch."""

import argparse
import hashlib
import json
from pathlib import Path
from tools.read_recipe import read_recipe
from comfyui_to_python.experiments.reconstruct import compile_variation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script")
    parser.add_argument("target")
    parser.add_argument("--candidate", action="store_true")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    source = Path(args.script)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    record = read_recipe(source)
    raw = json.loads(Path(args.target).read_text())
    target = raw["api_prompt"] if args.candidate else raw
    bundle = compile_variation(
        record, target, candidate=raw if args.candidate else None
    )
    if before != hashlib.sha256(source.read_bytes()).hexdigest():
        raise ValueError("Source changed during compilation")
    bundle["script_sha256"] = before
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    for name, value in (
        ("patch.json", bundle["patch"]),
        ("api.json", bundle["api_prompt"]),
        ("frontend.json", bundle["frontend_workflow"]),
        ("variation.json", bundle),
    ):
        if value is not None:
            (out / name).write_text(
                json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
            )
    print(
        json.dumps(
            {
                "out": str(out),
                "effective_prompt_sha256": bundle["effective_prompt_sha256"],
                "frontend_status": bundle["frontend_status"],
                "execution_status": bundle["execution_status"],
            }
        )
    )


if __name__ == "__main__":
    main()
