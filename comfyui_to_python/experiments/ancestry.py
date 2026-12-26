"""Verify explicit immutable materialization chains; no execution or file discovery."""

import ast
from pathlib import Path

from tools.materialize_variation import without_recipe
from tools.read_recipe import read_recipe
from .ingest import digest_ref, MAX_BLOB
from .lineage import canonical_text
from .reconstruct import compile_variation


def load_source(path):
    path = Path(path)
    with path.open("rb") as file:
        raw = file.read(MAX_BLOB + 1)
    if len(raw) > MAX_BLOB:
        raise ValueError("Script exceeds intake limit")
    record = read_recipe(path)
    if path.read_bytes() != raw:
        raise ValueError("Source changed during read")
    if record["manifest"] is None:
        raise ValueError("Missing source manifest")
    return raw, record


def verify_ancestry(source_bytes, source, parents=()):
    """Parents supplied explicitly; verify every link back to a root.

    With no parent files, retain the immediate recipe as its own stratum.
    No unverified parent claim changes comparison identity.
    """
    child_bytes, child = source_bytes, source
    chain = [
        {
            "script_artifact": digest_ref(child_bytes),
            "recipe_sha256": child["manifest"]["recipe_sha256"],
        }
    ]
    parents = list(parents)
    if not parents:
        return chain
    if len(parents) > 32:
        raise ValueError("Ancestry depth exceeds limit")
    by_ref = {}
    for path in parents:
        raw, rec = load_source(path)
        ref = digest_ref(raw)
        if ref in by_ref:
            raise ValueError("Duplicate parent artifact")
        by_ref[ref] = (raw, rec)
    seen = {chain[0]["script_artifact"]}
    while child["manifest"].get("materialized_from") is not None:
        m = child["manifest"]
        link = m["materialized_from"]
        ref = link["script_artifact"]
        if ref in seen or ref not in by_ref:
            raise ValueError("Missing or cyclic parent artifact")
        raw, parent = by_ref.pop(ref)
        pm = parent["manifest"]
        if (
            link["script_id"] != pm["script_id"]
            or link["recipe_sha256"] != pm["recipe_sha256"]
        ):
            raise ValueError("Parent manifest identity mismatch")
        if without_recipe(ast.parse(raw)) != without_recipe(ast.parse(child_bytes)):
            raise ValueError("Nonrecipe parent code differs")
        ignored = {
            "script_id",
            "recipe_sha256",
            "has_frontend_workflow",
            "materialized_from",
        }
        if canonical_text(
            {k: v for k, v in m.items() if k not in ignored}
        ) != canonical_text({k: v for k, v in pm.items() if k not in ignored}):
            raise ValueError("Materialized manifest contract differs")
        variation = compile_variation(parent, child["api_prompt"])
        if canonical_text(variation["patch"]["changes"]) != canonical_text(
            link["changes"]
        ) or canonical_text(variation["frontend_workflow"]) != canonical_text(
            child["frontend_workflow"]
        ):
            raise ValueError("Parent transformation mismatch")
        if m["script_id"] == pm["script_id"]:
            raise ValueError("Reused parent script identity")
        chain.append({"script_artifact": ref, "recipe_sha256": pm["recipe_sha256"]})
        seen.add(ref)
        child_bytes, child = raw, parent
    if by_ref:
        raise ValueError("Unused parent artifacts")
    return chain
