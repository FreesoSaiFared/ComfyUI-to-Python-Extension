"""Materialize a variation of trusted current exporter output, without execution."""

import argparse
import ast
import copy
import hashlib
import inspect
import json
import tempfile
import uuid
from pathlib import Path

from comfyui_to_python.experiments.reconstruct import compile_variation
from comfyui_to_python.experiments.lineage import canonical_text
from comfyui_to_python.generator.parameter_patch import canonical_digest
from comfyui_to_python.generator.managed_inputs import prepare_managed_inputs
from comfyui_to_python.generator.output_receipt import save_receipt_outputs
from tools.read_recipe import read_recipe


def unique(tree, predicate, name):
    matches = [n for n in tree.body if predicate(n)]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {name}")
    return matches[0]


def function(tree, name):
    return unique(
        tree, lambda n: isinstance(n, ast.FunctionDef) and n.name == name, name
    )


def digest(data):
    return hashlib.sha256(data).hexdigest()


def literal_slots(tree):
    assignment = unique(
        tree,
        lambda n: isinstance(n, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "SUPERFLUID_MANIFEST" for t in n.targets
        ),
        "manifest",
    )
    slots = [assignment.value]
    for name in ("build_workflow", "build_extra_pnginfo"):
        fn = function(tree, name)
        if len(fn.body) != 1 or not isinstance(fn.body[0], ast.Return):
            raise ValueError("Nonliteral recipe function")
        slots.append(fn.body[0].value)
    return slots


def replace_literals(raw, slots, values):
    lines = raw.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    edits = [
        (
            offsets[n.lineno - 1] + n.col_offset,
            offsets[n.end_lineno - 1] + n.end_col_offset,
            repr(v).encode("utf-8"),
        )
        for n, v in zip(slots, values)
    ]
    for start, end, value in sorted(edits, reverse=True):
        raw = raw[:start] + value + raw[end:]
    return raw


def without_recipe(tree):
    clone = copy.deepcopy(tree)
    slots = literal_slots(clone)
    for slot in slots:
        # Replace in place only at these three AST fields.
        for n in ast.walk(clone):
            for key, value in ast.iter_fields(n):
                if value is slot:
                    setattr(n, key, ast.Constant(None))
    return ast.dump(clone, include_attributes=False)


def materialize(source, target, *, candidate=None):
    raw = Path(source).read_bytes()
    record = read_recipe(source)
    if Path(source).read_bytes() != raw:
        raise ValueError("Source changed during read")
    tree = ast.parse(raw)
    # Reject old helper generations: regenerate from trusted resident export.
    for helper in (prepare_managed_inputs, save_receipt_outputs):
        expected = ast.parse(inspect.getsource(helper)).body[0]
        if ast.dump(function(tree, helper.__name__)) != ast.dump(expected):
            raise ValueError(
                "Regenerate source with current exporter before materializing"
            )
    bundle = compile_variation(record, target, candidate=candidate)
    main = function(tree, "main")
    expressions = {ast.dump(n) for n in ast.walk(main) if isinstance(n, ast.Subscript)}
    for change in bundle["patch"]["changes"]:
        expression = ast.parse(
            f'prompt[{change["node"]!r}]["inputs"][{change["input"]!r}]', mode="eval"
        ).body
        if ast.dump(expression) not in expressions:
            raise ValueError("Changed input has no generated runtime prompt lookup")
    parent = record["manifest"]
    new_recipe = {
        "api_prompt": bundle["api_prompt"],
        "frontend_workflow": bundle["frontend_workflow"],
        "queue_size": parent["queue_size"],
    }
    manifest = copy.deepcopy(parent)
    manifest.update(
        script_id=str(uuid.uuid4()),
        recipe_sha256=canonical_digest(new_recipe),
        has_frontend_workflow=new_recipe["frontend_workflow"] is not None,
        materialized_from={
            "script_artifact": "art:" + digest(raw),
            "script_id": parent["script_id"],
            "recipe_sha256": parent["recipe_sha256"],
            "candidate_id": bundle["candidate_id"],
            "changes": bundle["patch"]["changes"],
        },
    )
    frontend = new_recipe["frontend_workflow"]
    output = replace_literals(
        raw,
        literal_slots(tree),
        [
            manifest,
            new_recipe["api_prompt"],
            None if frontend is None else {"workflow": frontend},
        ],
    )
    result = ast.parse(output)
    if without_recipe(tree) != without_recipe(result):
        raise ValueError("Nonrecipe code changed")
    compile(output, "materialized.py", "exec")
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "entry.py"
        path.write_bytes(output)
        check = read_recipe(path)
    if canonical_text(check) != canonical_text(
        {
            "manifest": manifest,
            "api_prompt": new_recipe["api_prompt"],
            "frontend_workflow": frontend,
        }
    ):
        raise ValueError("Materialized roundtrip mismatch")
    receipt = {
        "schema": "superfluid.materialization.v1",
        "script_artifact": "art:" + digest(output),
        "recipe_sha256": manifest["recipe_sha256"],
        "script_id": manifest["script_id"],
        "materialized_from": manifest["materialized_from"],
        "frontend_status": bundle["frontend_status"],
        "effective_prompt_sha256": bundle["effective_prompt_sha256"],
        "execution_status": "unexecuted",
    }
    return output, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("target")
    parser.add_argument("--candidate", action="store_true")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    target = json.loads(Path(args.target).read_text())
    output, receipt = materialize(
        args.source,
        target["api_prompt"] if args.candidate else target,
        candidate=target if args.candidate else None,
    )
    root = Path(args.out)
    root.mkdir(parents=True, exist_ok=False)
    (root / "entry.py").write_bytes(output)
    (root / "materialization.json").write_text(
        json.dumps(receipt, indent=2, ensure_ascii=False) + "\n"
    )
    print(json.dumps(receipt, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
