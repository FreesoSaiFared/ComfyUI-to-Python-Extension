import copy
import hashlib
import json
import math
from .seed_policy import resolve_seed


def canonical_digest(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def apply_parameter_patch(recipe, manifest, allowed, patch):
    """Atomic scalar replacements only; no topology or node-class changes."""
    if canonical_digest(recipe) != manifest["recipe_sha256"]:
        raise ValueError("Base recipe hash mismatch")
    result = copy.deepcopy(recipe["api_prompt"])
    if patch is None:
        return result, []
    if not isinstance(patch, dict) or set(patch) != {
        "schema",
        "base_recipe_sha256",
        "changes",
    }:
        raise ValueError("Invalid patch envelope")
    if (
        patch["schema"] != "superfluid.patch.v1"
        or patch["base_recipe_sha256"] != manifest["recipe_sha256"]
    ):
        raise ValueError("Patch base or schema mismatch")
    if not isinstance(patch["changes"], list) or not patch["changes"]:
        raise ValueError("Empty or invalid changes")
    seen = set()
    normalized = []
    for change in patch["changes"]:
        if not isinstance(change, dict) or set(change) != {
            "node",
            "input",
            "before",
            "after",
        }:
            raise ValueError("Invalid change")
        node, key = change["node"], change["input"]
        if not isinstance(node, str) or not isinstance(key, str):
            raise ValueError("Node and input must be strings")
        if (node, key) in seen or key not in allowed.get(node, []):
            raise ValueError("Duplicate or non-patchable input")
        seen.add((node, key))
        old = result[node]["inputs"][key]
        before, after = change["before"], change["after"]
        if (
            type(old) not in (str, int, float, bool)
            or type(before) is not type(old)
            or old != before
            or type(after) is not type(old)
        ):
            raise ValueError("Type or expected value mismatch")
        if isinstance(after, float) and not math.isfinite(after):
            raise ValueError("Nonfinite parameter")
        if old == after:
            raise ValueError("No-op parameter change")
        if key in ("seed", "noise_seed"):
            resolve_seed(after, as_string=isinstance(after, str))
        result[node]["inputs"][key] = after
        normalized.append(copy.deepcopy(change))
    return result, sorted(normalized, key=lambda x: (x["node"], x["input"]))
