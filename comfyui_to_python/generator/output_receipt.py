"""Portable output receipt helpers; inlined into standalone exports."""

import copy
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


def output_context(queue_size):
    """Use renderd's existing process contract, or a local receipt destination."""
    managed = [
        os.environ.get(k)
        for k in (
            "RENDER_REQUEST",
            "RENDER_RESULT",
            "RENDER_OUTPUT_DIR",
            "RENDER_INPUT_DIR",
        )
    ]
    if any(managed) and not all(managed):
        raise ValueError("Incomplete renderd output context")
    if all(managed):
        if queue_size != 1:
            raise ValueError("renderd selection requires queue_size=1")
        request_path, result_path, output_dir, input_dir = map(Path, managed)
        request = json.loads(request_path.read_text(encoding="utf-8"))
        job_id = request["job_id"]
        inputs = request["request"]["inputs"]
        if not re.fullmatch(r"job:[0-7][0-9A-HJKMNP-TV-Z]{25}", job_id):
            raise ValueError("Invalid coordinator job ID")
        return {
            "managed": True,
            "request": request,
            "input_root": str(input_dir.resolve(strict=True)),
            "job_id": job_id,
            "source_service": inputs["target_service"],
            "recipe_artifact": inputs["recipe"]["artifact_id"],
            "selection": inputs["selection"],
            "root": str(output_dir.resolve()),
            "result_path": str(result_path.resolve()),
        }
    return {"managed": False, "result_path": os.environ.get("SUPERFLUID_RESULT_FILE")}


def save_receipt_outputs(node_id, result, root, prompt, metadata, receipts, context):
    """Read only SaveImage-returned files, never scan an output directory."""
    if not isinstance(result, dict) or not isinstance(
        result.get("ui", {}).get("images"), list
    ):
        raise ValueError("SaveImage did not return an image list")
    root = Path(root).resolve()
    if context["managed"] and root != Path(context["root"]):
        raise ValueError("SaveImage wrote outside managed output root")
    sf = metadata["superfluid"]
    # Only seeds in this output node's dependency graph are relevant.
    pending, visited = [node_id], set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        for value in prompt[current]["inputs"].values():
            if (
                isinstance(value, list)
                and len(value) == 2
                and isinstance(value[0], str)
                and value[0] in prompt
            ):
                pending.append(value[0])
    realized = {k: v for k, v in sf["realized_seeds"].items() if k in visited}
    seed_values = {v for values in realized.values() for v in values.values()}
    seed = next(iter(seed_values)) if len(seed_values) == 1 else None
    for index, image in enumerate(result["ui"]["images"]):
        if image.get("type") != "output":
            raise ValueError("Expected persistent SaveImage output")
        filename, subfolder = image["filename"], image.get("subfolder", "")
        if (
            not isinstance(filename, str)
            or Path(filename).name != filename
            or not isinstance(subfolder, str)
        ):
            raise ValueError("Invalid output path")
        candidate = root / subfolder / filename
        path = candidate.resolve()
        if (
            not path.is_relative_to(root)
            or candidate.is_symlink()
            or not path.is_file()
            or path.suffix.lower() != ".png"
        ):
            raise ValueError("Invalid saved PNG path")
        digest = hashlib.sha256()
        count = 0
        with path.open("rb") as file:
            if file.read(8) != b"\x89PNG\r\n\x1a\n":
                raise ValueError("Invalid PNG signature")
            file.seek(0)
            for block in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(block)
                count += len(block)
        artifact_id = "art:" + digest.hexdigest()
        record = {
            "path": str(path.relative_to(root)) if context["managed"] else str(path),
            "artifact_id": artifact_id,
            "node_id": node_id,
            "batch_index": index,
            "media_type": "image/png",
            "byte_count": count,
            "seed": seed,
            "iteration": sf["iteration"],
            "provenance": {
                "job_id": context.get("job_id"),
                "source_service": context.get("source_service"),
                "workflow_ref": context.get("recipe_artifact"),
                "script_id": sf["script_id"],
                "recipe_sha256": sf["recipe_sha256"],
                "execution_id": sf["execution_id"],
                "realized_prompt": copy.deepcopy(prompt),
                "realized_seeds": copy.deepcopy(realized),
                "parameter_changes": copy.deepcopy(sf.get("parameter_changes", [])),
                "input_bindings": copy.deepcopy(sf.get("input_bindings", [])),
                "materialized_from": copy.deepcopy(sf.get("materialized_from")),
            },
        }
        record["provenance"]["realized_prompt_sha256"] = hashlib.sha256(
            json.dumps(
                prompt,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        receipts.append(record)


def finish_output_receipt(receipts, context, metadata):
    """Atomically publish local evidence; renderd owns canonical registration."""
    if not receipts and not context["managed"]:
        return
    if context["managed"]:
        selection = context["selection"]
        selected = [
            r
            for r in receipts
            if r["node_id"] == selection["node_id"]
            and r["batch_index"] == selection["batch_index"]
        ]
        if len(selected) != 1:
            raise ValueError("Selected output missing or ambiguous")
        # No invented seed when multiple upstream seed values are present.
        if selected[0]["seed"] is None and selected[0]["provenance"]["realized_seeds"]:
            raise ValueError("Selected output has ambiguous seed provenance")
        if (selected[0]["seed"] or "0") != context["request"]["request"]["inputs"][
            "generation_seed"
        ]:
            raise ValueError("Realized selected seed differs from managed request")
    path = Path(
        context["result_path"]
        or ("superfluid-" + metadata["superfluid"]["execution_id"] + ".json")
    )
    record = {
        "schema": "superfluid.output-receipt.v1",
        "execution_id": metadata["superfluid"]["execution_id"],
        "outputs": receipts,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".superfluid-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(record, file, ensure_ascii=False, allow_nan=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
