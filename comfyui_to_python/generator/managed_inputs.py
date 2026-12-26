"""Validate the existing renderd Python attempt contract before model loading."""

import copy
import hashlib
import re
from pathlib import Path
from .seed_policy import resolve_seed


def managed_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return "art:" + digest.hexdigest()


def prepare_managed_inputs(graph, manifest, context, seed_mode, patch, script_path):
    if not context["managed"]:
        return graph, []
    request = context["request"]
    p = request["request"]["inputs"]
    recipe = p["recipe"]
    if p["version"] != "render.job.v1" or recipe["kind"] != "python-entrypoint":
        raise ValueError("Expected render.job.v1 Python entrypoint")
    if (
        recipe["recipe_sha256"] != manifest["recipe_sha256"]
        or managed_hash(script_path) != recipe["artifact_id"]
    ):
        raise ValueError("Managed script or recipe identity mismatch")
    if seed_mode != "fixed" or patch is not None:
        raise ValueError(
            "Managed jobs require fixed seed and immutable script; materialize variations before registration"
        )
    expected = p["generation_seed"]
    if not isinstance(expected, str) or str(resolve_seed(expected)) != expected:
        raise ValueError("Invalid managed seed")
    seeds = set()
    for node in graph.values():
        for key in ("seed", "noise_seed"):
            if key in node["inputs"]:
                seeds.add(str(resolve_seed(node["inputs"][key])))
    if len(seeds) > 1 or (seeds and expected not in seeds):
        raise ValueError("Managed generation seed mismatch or ambiguity")
    deterministic = {
        "LoadImage",
        "LoadImageMask",
        "ImageScale",
        "ImageScaleBy",
        "ImageCrop",
        "ImageInvert",
        "SaveImage",
        "PreviewImage",
    }
    if not seeds and (
        expected != "0"
        or any(n["class_type"] not in deterministic for n in graph.values())
    ):
        raise ValueError("Missing supported base seed")
    selection = p["selection"]
    if (
        graph.get(selection["node_id"], {}).get("class_type") != "SaveImage"
        or type(selection["batch_index"]) is not int
        or selection["batch_index"] < 0
    ):
        raise ValueError("Managed output must select a SaveImage node and valid index")
    root = Path(context["input_root"])
    paths = request["input_paths"]
    result = copy.deepcopy(graph)
    bound = set()
    names = set()
    receipts = []
    for item in p["input_artifacts"]:
        name, node, key = item["name"], item["node_id"], item["input_name"]
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", name)
            or name in (".", "..")
            or name in names
        ):
            raise ValueError("Invalid or duplicate binding name")
        if (
            (node, key) in bound
            or key != "image"
            or result.get(node, {}).get("class_type")
            not in ("LoadImage", "LoadImageMask")
            or not isinstance(result[node]["inputs"].get(key), str)
        ):
            raise ValueError("Unsupported or duplicate input binding")
        path = root / name
        if (
            path.is_symlink()
            or not path.is_file()
            or path.resolve().parent != root
            or Path(paths[name]) != path
        ):
            raise ValueError("Staged input path mismatch")
        if managed_hash(path) != item["artifact_id"]:
            raise ValueError("Staged input digest mismatch")
        names.add(name)
        bound.add((node, key))
        result[node]["inputs"][key] = name
        receipts.append(
            {
                "node_id": node,
                "input_name": key,
                "name": name,
                "artifact_id": item["artifact_id"],
            }
        )
    if set(paths) != names:
        raise ValueError("Unexpected staged input path")
    for node, entry in result.items():
        if (
            entry["class_type"] in ("LoadImage", "LoadImageMask")
            and (node, "image") not in bound
        ):
            raise ValueError("Unbound managed image input")
    return result, receipts


def verify_managed_inputs(context, bindings):
    if context["managed"]:
        for item in bindings:
            path = Path(context["input_root"]) / item["name"]
            if path.is_symlink() or managed_hash(path) != item["artifact_id"]:
                raise ValueError("Staged input changed during execution")
