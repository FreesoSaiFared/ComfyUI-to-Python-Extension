"""Opt-in, execution-bracketed fingerprints; not a claim of exhaustive dependency capture."""

import hashlib
import inspect
import os
import platform
import stat
import sys
from pathlib import Path
from .parameter_patch import canonical_digest


def control_file_identity(path):
    resolved = Path(path).resolve(strict=True)
    digest = hashlib.sha256()
    with resolved.open("rb") as f:
        before = os.fstat(f.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"Not a regular control file: {resolved}")
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(f.fileno())

    def stamp(s):
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

    if stamp(before) != stamp(after) or stamp(after) != stamp(resolved.stat()):
        raise ValueError(f"Control file changed while hashing: {resolved}")
    return {
        "path": str(resolved),
        "artifact_id": "art:" + digest.hexdigest(),
        "bytes": before.st_size,
        "stat": list(stamp(before)),
    }


def capture_control_plan(prompt, mappings, folder_paths, torch):
    """Resolve literal inputs for supported loader families, retain coverage gaps."""
    known = {
        "CheckpointLoaderSimple": {"ckpt_name": "checkpoints"},
        "CheckpointLoader": {"ckpt_name": "checkpoints", "config_name": "configs"},
        "UNETLoader": {"unet_name": "diffusion_models"},
        "UnetLoaderGGUF": {"unet_name": "unet"},
        "UnetLoaderGGUFAdvanced": {"unet_name": "unet"},
        "CLIPLoader": {"clip_name": "text_encoders"},
        "CLIPLoaderGGUF": {"clip_name": "clip"},
        "DualCLIPLoader": {
            "clip_name1": "text_encoders",
            "clip_name2": "text_encoders",
        },
        "VAELoader": {"vae_name": "vae"},
        "LoraLoader": {"lora_name": "loras"},
        "LoraLoaderModelOnly": {"lora_name": "loras"},
        "ControlNetLoader": {"control_net_name": "controlnet"},
        "DiffControlNetLoader": {"control_net_name": "controlnet"},
        "CLIPVisionLoader": {"clip_name": "clip_vision"},
        "UpscaleModelLoader": {"model_name": "upscale_models"},
        "LoadImage": {"image": "input_image"},
        "LoadImageMask": {"image": "input_image"},
    }
    files = {"runtime": {}, "assets": {}, "inputs": {}}
    gaps = []
    for node_id, node in sorted(prompt.items()):
        cls = node["class_type"]
        try:
            files["runtime"]["node:" + cls] = str(
                Path(inspect.getfile(mappings[cls])).resolve()
            )
        except (KeyError, OSError, TypeError):
            gaps.append(
                {"node": node_id, "reason": "node implementation source unresolved"}
            )
        if cls not in known:
            # Unknown custom dependencies are not silently treated as captured.
            if "load" in cls.lower() or any(
                k.endswith(("_name", "_path", "_file")) for k in node["inputs"]
            ):
                gaps.append(
                    {
                        "node": node_id,
                        "reason": "unclassified possible external dependency",
                    }
                )
            continue
        for key, category in known[cls].items():
            value = node["inputs"].get(key)
            if not isinstance(value, str):
                gaps.append(
                    {
                        "node": node_id,
                        "input": key,
                        "reason": "nonliteral or absent binding",
                    }
                )
                continue
            try:
                if category == "input_image":
                    path = folder_paths.get_annotated_filepath(value)
                else:
                    path = folder_paths.get_full_path(category, value)
                if not path or not Path(path).is_file():
                    raise FileNotFoundError(value)
                group = "inputs" if category == "input_image" else "assets"
                files[group][node_id + ":" + key] = str(Path(path).resolve())
            except (OSError, KeyError, ValueError):
                gaps.append(
                    {"node": node_id, "input": key, "reason": "file unresolved"}
                )
    files["runtime"]["python_executable"] = sys.executable
    for name in (
        "folder_paths",
        "nodes",
        "comfy.sd",
        "comfy.samplers",
        "comfy.model_management",
        "comfy.utils",
        "torch",
    ):
        module = sys.modules.get(name)
        path = getattr(module, "__file__", None)
        if path and Path(path).is_file():
            files["runtime"]["module:" + name] = str(Path(path).resolve())
        else:
            gaps.append({"module": name, "reason": "runtime module source unavailable"})
    runtime = {
        "python": sys.version,
        "platform": platform.platform(),
        "torch": str(getattr(torch, "__version__", "unknown")),
        "cuda_build": str(getattr(getattr(torch, "version", None), "cuda", None)),
        "argv": list(sys.argv[1:]),
    }
    return {"files": files, "runtime": runtime, "gaps": gaps}


def snapshot_controls(plan):
    """Hash each distinct resolved file once per snapshot."""
    cache = {}
    groups = {}
    for group, bindings in plan["files"].items():
        groups[group] = {}
        for name, path in sorted(bindings.items()):
            if path not in cache:
                cache[path] = control_file_identity(path)
            groups[group][name] = cache[path]
    return {"files": groups, "runtime": plan["runtime"], "gaps": plan["gaps"]}


def finish_control_capture(before, after):
    """Check declared files across the execution bracket; never certify completeness."""
    if before != after:
        raise ValueError("Resolved control evidence changed during execution")
    runtime = {
        "environment": before["runtime"],
        "files": {
            name: row["artifact_id"] for name, row in before["files"]["runtime"].items()
        },
    }
    return {
        "schema": "superfluid.control-evidence.v1",
        "status": "resolved_files_stable_partial_coverage",
        "runtime_ref": "art:" + canonical_digest(runtime),
        "runtime_manifest": runtime,
        "asset_refs": {
            name: row["artifact_id"] for name, row in before["files"]["assets"].items()
        },
        "input_artifacts": {
            name: row["artifact_id"] for name, row in before["files"]["inputs"].items()
        },
        "snapshot": before,
        "limitations": [
            "Resolved paths and bracketed file hashes do not prove which tensors were consumed.",
            "Transitive imports, embeddings, dynamic custom-node dependencies and GPU nondeterminism are not exhaustively captured.",
        ],
    }
