"""Compile a candidate into a base-bound patch and optionally a paired UI graph."""

import copy
from ..generator.parameter_patch import apply_parameter_patch, canonical_digest
from .lineage import configuration, scalar_delta, canonical_text

# Explicit widget layouts only. No positional guesses based on JSON key order.
# None denotes the frontend-only seed control.
WIDGETS = {
    "KSampler": ("seed", None, "steps", "cfg", "sampler_name", "scheduler", "denoise"),
    "CLIPTextEncode": ("text",),
    "EmptyLatentImage": ("width", "height", "batch_size"),
    "ImageScale": ("upscale_method", "width", "height", "crop"),
    "SaveImage": ("filename_prefix",),
}


def rebuild_frontend(frontend, base, changes):
    if frontend is None:
        return None, "original_frontend_unavailable"
    result = copy.deepcopy(frontend)
    try:
        nodes = result["nodes"]
        indexed = {str(n["id"]): n for n in nodes}
        if len(indexed) != len(nodes):
            raise ValueError("duplicate frontend node ID")
        by_node = {}
        for change in changes:
            by_node.setdefault(change["node"], []).append(change)
        for node_id, delta in by_node.items():
            n = indexed[node_id]
            graph_node = base[node_id]
            cls = graph_node["class_type"]
            layout = WIDGETS.get(cls)
            values = n.get("widgets_values")
            if (
                n["type"] != cls
                or layout is None
                or not isinstance(values, list)
                or len(values) != len(layout)
            ):
                raise ValueError("unsupported widget layout: " + node_id)
            for i, key in enumerate(layout):
                if key is None:
                    if values[i] != "fixed":
                        raise ValueError("frontend seed control is not fixed")
                    continue
                if key not in graph_node["inputs"] or canonical_text(
                    values[i]
                ) != canonical_text(graph_node["inputs"][key]):
                    raise ValueError(
                        "original API/frontend widget mismatch: " + node_id + ":" + key
                    )
                if any(
                    inp.get("name") == key and inp.get("link") is not None
                    for inp in n.get("inputs", [])
                ):
                    raise ValueError("connected widget: " + node_id + ":" + key)
            for change in delta:
                if change["input"] not in layout:
                    raise ValueError("unsupported changed widget")
                values[layout.index(change["input"])] = change["after"]
        return result, "supported_changed_widgets_matched"
    except (ValueError, KeyError, TypeError) as exc:
        return None, str(exc)


def compile_variation(record, target, *, candidate=None):
    manifest = record.get("manifest")
    if not manifest or manifest.get("schema") != "superfluid.recipe.v1":
        raise ValueError("Current Superfluid recipe manifest required")
    base = {
        "api_prompt": record["api_prompt"],
        "frontend_workflow": record["frontend_workflow"],
        "queue_size": manifest["queue_size"],
    }
    if candidate is not None:
        if candidate.get("recipe_sha256") != manifest["recipe_sha256"]:
            raise ValueError("Candidate belongs to another base recipe")
        verified = configuration(
            candidate["recipe_sha256"], candidate["api_prompt"], candidate["controls"]
        )
        if canonical_text(verified) != canonical_text(candidate) or canonical_text(
            target
        ) != canonical_text(verified["api_prompt"]):
            raise ValueError("Candidate identity mismatch")
    delta = scalar_delta(base["api_prompt"], target)
    if not delta:
        raise ValueError("No parameter changes from base")
    if candidate is not None:
        # A controlled candidate must not silently alter declared file bindings.
        for change in delta:
            binding = change["node"] + ":" + change["input"]
            controls = candidate["controls"]
            if (
                binding in controls["asset_refs"]
                or binding in controls["input_artifacts"]
            ):
                raise ValueError("Candidate changes a declared file binding")
    patch = {
        "schema": "superfluid.patch.v1",
        "base_recipe_sha256": manifest["recipe_sha256"],
        "changes": delta,
    }
    effective, normalized = apply_parameter_patch(
        base, manifest, manifest["patchable_inputs"], patch
    )
    if canonical_text(effective) != canonical_text(target):
        raise ValueError("Effective target mismatch")
    patch["changes"] = normalized
    frontend, status = rebuild_frontend(
        base["frontend_workflow"], base["api_prompt"], normalized
    )
    return {
        "schema": "superfluid.variation.v1",
        "base_recipe_sha256": manifest["recipe_sha256"],
        "candidate_id": candidate["id"] if candidate is not None else None,
        "patch": patch,
        "api_prompt": effective,
        "frontend_workflow": frontend,
        "frontend_status": status,
        "effective_prompt_sha256": canonical_digest(effective),
        "backend_validation": "not_performed",
        "execution_status": "unexecuted",
    }
