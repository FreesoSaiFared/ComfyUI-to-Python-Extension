import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from PIL import Image, PngImagePlugin

from comfyui_to_python.experiments.evaluation import initialize, store_task
from comfyui_to_python.experiments.gallery import build_gallery, comparison
from comfyui_to_python.experiments.ingest import direct_png, record_evidence


class GalleryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "evidence.sqlite"
        self.files = {}
        self.records = []
        with sqlite3.connect(self.db) as db:
            initialize(db)
            for i, seed in enumerate((2**64 - 2, 2**64 - 1)):
                path = self.root / f"{i}.png"
                metadata = PngImagePlugin.PngInfo()
                graph = {
                    "1": {
                        "class_type": "Test",
                        "inputs": {
                            "seed": seed,
                            "text": (
                                "</script><script>bad()</script>" if i else "original"
                            ),
                        },
                    }
                }
                metadata.add_text("prompt", json.dumps(graph))
                Image.new("RGB", (2, 2), (i, 0, 0)).save(path, pnginfo=metadata)
                record = direct_png(path)
                key = record_evidence(db, record)
                self.files[key] = str(path)
                self.records.append(record)
            store_task(
                db, {"phase": "blind", "mapping": {"private": "DO_NOT_EXPORT_MAPPING"}}
            )

    def test_exact_snapshot_and_no_private_mapping(self):
        before = self.db.read_bytes()
        out = self.root / "gallery"
        result = build_gallery(self.db, out, self.files)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(result["observations"], 2)
        self.assertEqual(result["ordered_comparisons"], 2)
        html = (out / "index.html").read_text()
        self.assertNotIn("DO_NOT_EXPORT_MAPPING", html)
        self.assertNotIn("</script><script>bad()", html)
        model = json.loads(
            html.split('<script id="model" type="application/json">', 1)[1].split(
                "</script>", 1
            )[0]
        )
        self.assertEqual(model["evaluation_task_counts"], {"blind": 1})
        values = [json.loads(v) for v in model["comparisons"].values()]
        self.assertTrue(
            any(
                c["after"] == 2**64 - 1
                for v in values
                for c in v["changes"]
                if c["input"] == "seed"
            )
        )
        for item in model["items"]:
            self.assertEqual(
                (out / item["image"]).read_bytes(),
                Path(self.files[item["id"]]).read_bytes(),
            )
            self.assertTrue((out / item["evidence"]).is_file())

    def test_tamper_no_partial_publication(self):
        path = Path(next(iter(self.files.values())))
        path.write_bytes(b"tampered")
        out = self.root / "gallery"
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            build_gallery(self.db, out, self.files)
        self.assertFalse(out.exists())

    def test_structural_comparison(self):
        a, b = self.records
        b["png"]["metadata"]["prompt"]["2"] = {"class_type": "New", "inputs": {}}
        result = comparison(a, b)
        self.assertEqual(result["kind"], "structural_or_nonscalar_difference")
        self.assertTrue(
            any(c["kind"] == "added" and c["node"] == "2" for c in result["changes"])
        )
