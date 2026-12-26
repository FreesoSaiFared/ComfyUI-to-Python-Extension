"""Read an exported Python recipe as data, without importing or executing it."""

import argparse
import ast
import hashlib
import json
from pathlib import Path


def read_recipe(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    manifest = None
    data = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "SUPERFLUID_MANIFEST"
            for t in node.targets
        ):
            manifest = ast.literal_eval(node.value)
        if isinstance(node, ast.FunctionDef) and node.name in (
            "build_workflow",
            "build_extra_pnginfo",
        ):
            if len(node.body) != 1 or not isinstance(node.body[0], ast.Return):
                raise ValueError(f"Nonliteral recipe function: {node.name}")
            data[node.name] = ast.literal_eval(node.body[0].value)
    if not isinstance(data.get("build_workflow"), dict):
        raise ValueError("No literal API workflow")
    meta = data.get("build_extra_pnginfo")
    frontend = meta.get("workflow") if isinstance(meta, dict) else None
    result = {
        "manifest": manifest,
        "api_prompt": data["build_workflow"],
        "frontend_workflow": frontend,
    }
    if manifest is not None:
        recipe = {
            "api_prompt": result["api_prompt"],
            "frontend_workflow": frontend,
            "queue_size": manifest["queue_size"],
        }
        digest = hashlib.sha256(
            json.dumps(
                recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        if digest != manifest["recipe_sha256"]:
            raise ValueError("Recipe hash mismatch")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script")
    parser.add_argument(
        "--format",
        choices=("all", "manifest", "api_prompt", "frontend_workflow"),
        default="all",
    )
    args = parser.parse_args()
    record = read_recipe(args.script)
    output = record if args.format == "all" else record[args.format]
    if output is None:
        parser.error("Requested representation unavailable")
    print(json.dumps(output, indent=2, ensure_ascii=False))
