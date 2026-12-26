"""Reconcile trusted local receipts with image evidence, without asserting full controls."""

import json
from pathlib import Path

from ..generator.control_capture import finish_control_capture
from ..generator.parameter_patch import apply_parameter_patch, canonical_digest
from ..generator.seed_policy import resolve_seed
from .ingest import decode_png, digest_ref, MAX_BLOB
from .lineage import configuration, canonical_text, artifact_id
from .evaluation import lookup, ident
from tools.read_recipe import read_recipe
from .ancestry import verify_ancestry


def bounded(path):
    with Path(path).open("rb") as f:
        data = f.read(MAX_BLOB + 1)
    if len(data) > MAX_BLOB:
        raise ValueError("Evidence exceeds intake limit")
    return data


def reconcile(
    store,
    evidence_id,
    image_path,
    receipt_path,
    script_path,
    *,
    node_id,
    batch_index=0,
    iteration=0,
    parents=(),
):
    """Atomic admission of matching local evidence; runtime claims remain partial.

    Receipt and script must come from the trusted owner-local execution context.
    No live file hashing can attest historical model usage.
    """
    db = store.db
    evidence = lookup(db, "ingested_observations", evidence_id)
    if ident("evidence", evidence) != evidence_id:
        raise ValueError("Stored evidence digest mismatch")
    image = bounded(image_path)
    if (
        digest_ref(image) != evidence["artifact_id"]
        or len(image) != evidence["byte_count"]
        or decode_png(image) != evidence["png"]
    ):
        raise ValueError("Image evidence mismatch")
    receipt_bytes = bounded(receipt_path)
    receipt = json.loads(receipt_bytes)
    if receipt["schema"] != "superfluid.output-receipt.v1":
        raise ValueError("Expected output receipt")
    rows = [
        r
        for r in receipt["outputs"]
        if (r["node_id"], r["batch_index"], r["iteration"])
        == (node_id, batch_index, iteration)
    ]
    if (
        len(rows) != 1
        or type(iteration) is not int
        or iteration < 0
        or type(batch_index) is not int
        or batch_index < 0
    ):
        raise ValueError("Missing or ambiguous execution coordinate")
    row = rows[0]
    p = row["provenance"]
    if (
        row["artifact_id"] != evidence["artifact_id"]
        or row["byte_count"] != len(image)
        or row["media_type"] != "image/png"
    ):
        raise ValueError("Receipt output mismatch")
    if evidence.get("node_id") is not None and (
        evidence["node_id"],
        evidence["batch_index"],
    ) != (node_id, batch_index):
        raise ValueError("Evidence selection mismatch")
    if p["job_id"] != evidence.get("job_id"):
        raise ValueError("Receipt job identity mismatch")
    if p["job_id"] is not None and (
        evidence["source"] != "coordinator_completed"
        or evidence["workflow_ref"] != p["workflow_ref"]
        or row["seed"] != evidence["seed"]
    ):
        raise ValueError("Managed manifest disagreement")
    meta = evidence["png"]["metadata"]
    sf = meta.get("superfluid", {})
    if (
        not sf
        or sf.get("seed_mode") != "fixed"
        or not isinstance(receipt["execution_id"], str)
        or not receipt["execution_id"]
    ):
        raise ValueError("Missing fixed execution metadata")
    for key in (
        "execution_id",
        "script_id",
        "recipe_sha256",
        "job_id",
        "materialized_from",
        "parameter_changes",
        "input_bindings",
    ):
        if canonical_text(sf.get(key)) != canonical_text(p.get(key)):
            raise ValueError("PNG/receipt provenance mismatch: " + key)
    if receipt["execution_id"] != p["execution_id"] or sf["iteration"] != iteration:
        raise ValueError("Execution coordinate mismatch")
    graph = p["realized_prompt"]
    if (
        canonical_text(graph) != canonical_text(meta.get("prompt"))
        or canonical_digest(graph) != p["realized_prompt_sha256"]
    ):
        raise ValueError("Realized graph mismatch")
    if graph.get(node_id, {}).get("class_type") != "SaveImage":
        raise ValueError("Unsupported output node")
    source_bytes = bounded(script_path)
    source_ref = digest_ref(source_bytes)
    source = read_recipe(script_path)
    if bounded(script_path) != source_bytes:
        raise ValueError("Script changed during read")
    m = source["manifest"]
    if m is None or any(
        canonical_text(m.get(k)) != canonical_text(p.get(k))
        for k in ("script_id", "recipe_sha256", "materialized_from")
    ):
        raise ValueError("Source recipe identity mismatch")
    if p["workflow_ref"] is not None and p["workflow_ref"] != source_ref:
        raise ValueError("Managed source byte identity mismatch")
    recipe = {
        "api_prompt": source["api_prompt"],
        "frontend_workflow": source["frontend_workflow"],
        "queue_size": m["queue_size"],
    }
    changes = p["parameter_changes"]
    patch = (
        {
            "schema": "superfluid.patch.v1",
            "base_recipe_sha256": m["recipe_sha256"],
            "changes": changes,
        }
        if changes
        else None
    )
    expected, normalized = apply_parameter_patch(
        recipe, m, m["patchable_inputs"], patch
    )
    if normalized != changes:
        raise ValueError("Noncanonical parameter changes")
    controls = p.get("control_evidence")
    if not isinstance(controls, dict):
        raise ValueError("Missing execution-bracketed control receipt")
    snapshot = controls["snapshot"]
    if canonical_text(finish_control_capture(snapshot, snapshot)) != canonical_text(
        controls
    ):
        raise ValueError("Control receipt inconsistent")
    for group in snapshot["files"].values():
        for item in group.values():
            artifact_id(item["artifact_id"])
    # Match the binding against the captured input bytes. Scope is limited to
    # supported image bindings, not arbitrary dependencies of custom nodes.
    for binding in p["input_bindings"]:
        node, key = binding["node_id"], binding["input_name"]
        if (
            expected[node]["class_type"] not in ("LoadImage", "LoadImageMask")
            or key != "image"
            or controls["input_artifacts"].get(node + ":" + key)
            != binding["artifact_id"]
        ):
            raise ValueError("Input control binding mismatch")
        expected[node]["inputs"][key] = binding["name"]
    # Fixed scalar seeds can normalize between integer/string node interfaces.
    # Linked seeds are deliberately excluded from this first admission adapter.
    for node, n in expected.items():
        for key in ("seed", "noise_seed"):
            if key in n["inputs"]:
                old = n["inputs"][key]
                current = graph[node]["inputs"][key]
                if (
                    type(old) not in (int, str)
                    or type(current) not in (int, str)
                    or resolve_seed(old) != resolve_seed(current)
                ):
                    raise ValueError("Unverified fixed seed")
                n["inputs"][key] = current
                if sf.get("realized_seeds", {}).get(node, {}).get(key) != str(
                    resolve_seed(current)
                ):
                    raise ValueError("Realized seed metadata mismatch")
    if canonical_text(expected) != canonical_text(graph):
        raise ValueError("Source does not reconstruct realized graph")
    pending = [node_id]
    visited = set()
    while pending:
        n = pending.pop()
        if n in visited:
            continue
        visited.add(n)
        pending.extend(
            v[0]
            for v in graph[n]["inputs"].values()
            if isinstance(v, list)
            and len(v) == 2
            and isinstance(v[0], str)
            and v[0] in graph
        )
    seeds = {k: v for k, v in sf["realized_seeds"].items() if k in visited}
    seed_values = {v for values in seeds.values() for v in values.values()}
    if (
        canonical_text(seeds) != canonical_text(p["realized_seeds"])
        or len(seed_values) > 1
        or row["seed"] != (next(iter(seed_values)) if seed_values else None)
    ):
        raise ValueError("Output seed disagreement")
    chain = verify_ancestry(source_bytes, source, parents)
    cfg = configuration(
        chain[-1]["recipe_sha256"],
        graph,
        {
            "runtime_ref": controls["runtime_ref"],
            "asset_refs": controls["asset_refs"],
            "input_artifacts": controls["input_artifacts"],
            "selection": {"node_id": node_id, "batch_index": batch_index},
            "seed_policy": "fixed",
        },
    )
    ref = digest_ref(receipt_bytes)
    obs = {
        "schema": "superfluid.experiment-observation.v1",
        "config_id": cfg["id"],
        "artifact_id": evidence["artifact_id"],
        "byte_count": len(image),
        "evidence_ref": ref,
        "execution_id": p["execution_id"],
        "iteration": iteration,
        "verification": "receipt_and_png_consistent_partial_control_coverage",
    }
    obs["id"] = "obs:" + canonical_digest(obs)
    binding = {
        "schema": "superfluid.reconciliation.v1",
        "observation_id": obs["id"],
        "evidence_id": evidence_id,
        "receipt_ref": ref,
        "script_artifact": source_ref,
        "source_identity": (
            "managed_hash_matched" if p["workflow_ref"] else "local_manifest_matched"
        ),
        "verified_script_chain": chain,
        "control_status": controls["status"],
        "gaps": snapshot["gaps"],
        "limitations": controls["limitations"],
    }
    db.executescript("""
      CREATE TABLE IF NOT EXISTS execution_receipts(id TEXT PRIMARY KEY, bytes BLOB NOT NULL);
      CREATE TABLE IF NOT EXISTS reconciled_outputs(execution_id TEXT NOT NULL, iteration INTEGER NOT NULL, node_id TEXT NOT NULL, batch_index INTEGER NOT NULL, observation_id TEXT NOT NULL REFERENCES observations(id), body TEXT NOT NULL, PRIMARY KEY(execution_id,iteration,node_id,batch_index));
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute(
            "SELECT body FROM reconciled_outputs WHERE execution_id=? AND iteration=? AND node_id=? AND batch_index=?",
            (p["execution_id"], iteration, node_id, batch_index),
        ).fetchone()
        if old is not None and old[0] != canonical_text(binding):
            raise ValueError("Conflicting execution coordinate")
        db.execute(
            "INSERT OR IGNORE INTO configs VALUES (?,?)",
            (cfg["id"], canonical_text(cfg)),
        )
        db.execute(
            "INSERT OR IGNORE INTO observations VALUES (?,?,?,?)",
            (obs["id"], cfg["id"], obs["artifact_id"], canonical_text(obs)),
        )
        db.execute(
            "INSERT OR IGNORE INTO execution_receipts VALUES (?,?)",
            (ref, receipt_bytes),
        )
        db.execute(
            "INSERT OR IGNORE INTO reconciled_outputs VALUES (?,?,?,?,?,?)",
            (
                p["execution_id"],
                iteration,
                node_id,
                batch_index,
                obs["id"],
                canonical_text(binding),
            ),
        )
    return {"configuration": cfg, "observation": obs, "reconciliation": binding}
