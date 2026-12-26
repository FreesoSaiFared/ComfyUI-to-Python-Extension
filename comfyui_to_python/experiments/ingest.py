"""Read-only coordinator/direct PNG evidence intake; no submission or promotion."""

import hashlib
import io
import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from PIL import Image

from .lineage import artifact_id, canonical_text

JOB = re.compile(r"job:[0-7][0-9A-HJKMNP-TV-Z]{25}")
MAX_BLOB = 128 * 1024 * 1024


def digest_ref(data):
    return "art:" + hashlib.sha256(data).hexdigest()


def decode_png(data):
    with Image.open(io.BytesIO(data)) as image:
        if image.format != "PNG":
            raise ValueError("Expected PNG")
        info = image.info.copy()
        dimensions = list(image.size)
        image.verify()
    metadata = {}
    for key in ("prompt", "workflow", "superfluid"):
        if key in info:
            try:
                metadata[key] = json.loads(info[key])
            except (TypeError, ValueError):
                metadata[key + "_invalid"] = True
    return {"dimensions": dimensions, "metadata": metadata}


class CoordinatorReader:
    """Only GET fixed private origin endpoints. Never trusts a card's URL."""

    def __init__(self, fetch=None):
        self.fetch = fetch or self._get

    @staticmethod
    def _get(url):
        with urlopen(url, timeout=10) as response:
            data = response.read(MAX_BLOB + 1)
        if len(data) > MAX_BLOB:
            raise ValueError("Blob exceeds intake limit")
        return data

    def control(self, path, **params):
        return json.loads(
            self.fetch("http://127.0.0.1:8769/" + path + "?" + urlencode(params))
        )

    def blob(self, ref):
        artifact_id(ref)
        data = self.fetch("http://127.0.0.1:18188/artifacts/" + ref[4:])
        if digest_ref(data) != ref:
            raise ValueError("Artifact digest mismatch")
        return data

    def completed(self, job_id):
        if not JOB.fullmatch(job_id):
            raise ValueError("Invalid job identity")
        status = self.control("status", job_id=job_id)
        if (
            status.get("job_id") != job_id
            or status.get("status") != "completed"
            or status.get("ok") is not True
        ):
            raise ValueError("Not a completed coordinator job")
        events = self.control("events", job_id=job_id, after_seq=0)
        if not isinstance(events, list) or not events:
            raise ValueError("Missing job events")
        if any(
            e.get("job_id") != job_id or e.get("seq") != i
            for i, e in enumerate(events, 1)
        ):
            raise ValueError("Invalid event sequence")
        if events[-1].get("state") != "completed":
            raise ValueError("No terminal completed event")
        manifest_ref = status["result_manifest_ref"]
        manifest = json.loads(self.blob(manifest_ref))
        if (
            manifest.get("version") != "render.result.v1"
            or manifest.get("job_id") != job_id
        ):
            raise ValueError("Manifest identity mismatch")
        recipe_ref = manifest["recipe_artifact"]
        recipe = self.blob(recipe_ref)
        try:
            recipe_data = json.loads(recipe)
        except (UnicodeDecodeError, ValueError):
            recipe_data = None
        outputs = manifest["outputs"]
        if sum(o.get("role") == "selected" for o in outputs) != 1:
            raise ValueError("Invalid selected output count")
        expected = {o["artifact_id"] for o in outputs}
        if expected != set(status["artifacts"]) or expected != set(
            events[-1]["artifacts"]
        ):
            raise ValueError("Output identity mismatch")
        records = []
        for output in outputs:
            if output["media_type"] != "image/png":
                continue
            data = self.blob(output["artifact_id"])
            if len(data) != output["byte_count"]:
                raise ValueError("Output byte count mismatch")
            png = decode_png(data)
            records.append(
                {
                    "schema": "superfluid.ingested-observation.v1",
                    "source": "coordinator_completed",
                    "verification": "coordinator_status_events_manifest_and_bytes_verified",
                    "job_id": job_id,
                    "artifact_id": output["artifact_id"],
                    "node_id": output["node_id"],
                    "batch_index": output["batch_index"],
                    "seed": output["seed"],
                    "byte_count": len(data),
                    "workflow_ref": recipe_ref,
                    "metadata_ref": manifest_ref,
                    "worker_instance": manifest["worker_instance"],
                    "measured": manifest["measured"],
                    "recipe_data": recipe_data,
                    "png": png,
                    "promotion_source": (
                        "managed_seeded_output"
                        if output["seed"] is not None
                        else "managed_unseeded_output"
                    ),
                    "control_status": "unverified_runtime_and_model_hashes",
                }
            )
        return records


def direct_png(path, benchmark=None, node_id=None, batch_index=0):
    """Existing local image; metadata is evidence, not proof of execution."""
    path = Path(path)
    data = path.read_bytes()
    if len(data) > MAX_BLOB:
        raise ValueError("Blob exceeds intake limit")
    png = decode_png(data)
    evidence_ref = None
    source = "direct_png"
    if benchmark is not None:
        raw = Path(benchmark).read_bytes()
        evidence = json.loads(raw)
        output = evidence["output"][node_id]["images"][batch_index]
        if (
            evidence["status"].get("status_str") != "success"
            or evidence["status"].get("completed") is not True
            or output["filename"] != path.name
            or output.get("type") != "output"
            or not path.as_posix().endswith(
                "/"
                + (output.get("subfolder", "") + "/" if output.get("subfolder") else "")
                + output["filename"]
            )
        ):
            raise ValueError("Benchmark output mismatch")
        evidence_ref = digest_ref(raw)
        source = "direct_png_with_matching_benchmark_record"
    return {
        "schema": "superfluid.ingested-observation.v1",
        "source": source,
        "verification": "local_png_bytes_verified",
        "job_id": None,
        "artifact_id": digest_ref(data),
        "node_id": node_id,
        "batch_index": batch_index,
        "seed": None,
        "byte_count": len(data),
        "workflow_ref": None,
        "metadata_ref": evidence_ref,
        "png": png,
        "promotion_source": "not_coordinator_registered",
        "control_status": "unverified_runtime_and_model_hashes",
    }


def record_evidence(db, record):
    """Persist only in experiment database, not the coordinator's job database."""
    db.execute("""CREATE TABLE IF NOT EXISTS ingested_observations (
        id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, source TEXT NOT NULL, body TEXT NOT NULL
    )""")
    raw = canonical_text(record)
    ident = "evidence:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()
    with db:
        db.execute(
            "INSERT OR IGNORE INTO ingested_observations VALUES (?,?,?,?)",
            (ident, record["artifact_id"], record["source"], raw),
        )
    return ident
