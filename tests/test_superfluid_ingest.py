import copy
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image, PngImagePlugin

from comfyui_to_python.experiments.ingest import (
    CoordinatorReader,
    digest_ref,
    direct_png,
    record_evidence,
)


def png_bytes():
    buf = io.BytesIO()
    meta = PngImagePlugin.PngInfo()
    meta.add_text("prompt", '{"1":{"class_type":"Test","inputs":{"seed":7}}}')
    Image.new("RGB", (4, 4)).save(buf, format="PNG", pnginfo=meta)
    return buf.getvalue()


class IntakeTest(unittest.TestCase):
    def setUp(self):
        self.job = "job:01MASJ73JD24J8XYY892XF15X7"
        self.png = png_bytes()
        self.recipe = b'{"1":{"class_type":"Test","inputs":{"seed":7}}}'
        self.art = digest_ref(self.png)
        self.recipe_ref = digest_ref(self.recipe)
        self.manifest = {
            "version": "render.result.v1",
            "job_id": self.job,
            "recipe_artifact": self.recipe_ref,
            "worker_instance": "i9es:comfy-01",
            "measured": {},
            "outputs": [
                {
                    "artifact_id": self.art,
                    "role": "selected",
                    "node_id": "1",
                    "batch_index": 0,
                    "media_type": "image/png",
                    "byte_count": len(self.png),
                    "seed": "7",
                }
            ],
        }
        raw = json.dumps(self.manifest).encode()
        self.blobs = {
            self.art[4:]: self.png,
            self.recipe_ref[4:]: self.recipe,
            digest_ref(raw)[4:]: raw,
        }
        self.status = {
            "ok": True,
            "job_id": self.job,
            "status": "completed",
            "result_manifest_ref": digest_ref(raw),
            "artifacts": [self.art],
        }
        self.events = [
            {"job_id": self.job, "seq": 1, "state": "queued", "artifacts": []},
            {
                "job_id": self.job,
                "seq": 2,
                "state": "completed",
                "artifacts": [self.art],
            },
        ]
        self.reader = CoordinatorReader(self.fetch)

    def fetch(self, url):
        path = urlparse(url).path
        if path == "/status":
            return json.dumps(self.status).encode()
        if path == "/events":
            return json.dumps(self.events).encode()
        return self.blobs[path.rsplit("/", 1)[1]]

    def test_completed_and_replay(self):
        record = self.reader.completed(self.job)[0]
        self.assertEqual(record["artifact_id"], self.art)
        self.assertEqual(record["promotion_source"], "managed_seeded_output")
        self.assertEqual(record["png"]["dimensions"], [4, 4])
        self.assertEqual(record["metadata_ref"], self.status["result_manifest_ref"])
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.assertEqual(record_evidence(db, record), record_evidence(db, record))
        self.assertEqual(
            db.execute("SELECT count(*) FROM ingested_observations").fetchone()[0], 1
        )

    def test_tampering_and_incomplete(self):
        self.blobs[self.art[4:]] = b"wrong bytes"
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.reader.completed(self.job)
        self.blobs[self.art[4:]] = self.png
        self.events[-1]["seq"] = 4
        with self.assertRaisesRegex(ValueError, "event sequence"):
            self.reader.completed(self.job)
        self.events[-1]["seq"] = 2
        self.status["status"] = "running"
        with self.assertRaisesRegex(ValueError, "Not a completed"):
            self.reader.completed(self.job)

    def test_direct_is_not_managed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "images"
            root.mkdir()
            path = root / "test.png"
            path.write_bytes(self.png)
            bench = Path(d) / "benchmark.json"
            evidence = {
                "status": {"status_str": "success", "completed": True},
                "output": {
                    "1": {
                        "images": [
                            {
                                "filename": "test.png",
                                "subfolder": "images",
                                "type": "output",
                            }
                        ]
                    }
                },
            }
            bench.write_text(json.dumps(evidence))
            record = direct_png(path, bench, "1")
            self.assertEqual(record["artifact_id"], self.art)
            self.assertIsNone(record["job_id"])
            self.assertEqual(record["promotion_source"], "not_coordinator_registered")
            evidence["output"]["1"]["images"][0]["filename"] = "different.png"
            bench.write_text(json.dumps(evidence))
            with self.assertRaisesRegex(ValueError, "Benchmark output mismatch"):
                direct_png(path, bench, "1")
