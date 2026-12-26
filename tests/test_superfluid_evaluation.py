import copy
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from PIL import Image, PngImagePlugin

from comfyui_to_python.experiments.evaluation import (
    initialize,
    blind_task,
    informed_task,
    submit,
    lookup,
)
from comfyui_to_python.experiments.ingest import digest_ref, record_evidence


class EvaluationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.files = {}
        for seed, color in [(7, "red"), (8, "blue")]:
            p = self.root / f"secret-seed-{seed}.png"
            graph = {"1": {"class_type": "Sampler", "inputs": {"seed": seed}}}
            meta = PngImagePlugin.PngInfo()
            meta.add_text("prompt", json.dumps(graph))
            Image.new("RGB", (4, 4), color).save(p, pnginfo=meta)
            record = {
                "artifact_id": digest_ref(p.read_bytes()),
                "source": "fixture",
                "png": {"metadata": {"prompt": graph}},
            }
            key = record_evidence(self.db, record)
            self.files[key] = str(p)
        self.left, self.right = self.files
        self.response = {
            "observations": [
                {
                    "image": "A",
                    "location": "center",
                    "description": "visible flat color",
                }
            ],
            "preference": "A",
            "reason": "fixture preference",
            "limitations": ["small image"],
        }

    def prepare(self):
        return blind_task(
            self.db,
            self.left,
            self.right,
            "Compare visible color",
            self.root / "blind",
            local_files=self.files,
        )

    def test_blind_clean_and_mapping_private(self):
        task = self.prepare()
        target = self.root / "blind"
        for label in ("A", "B"):
            with Image.open(target / (label + ".png")) as im:
                self.assertEqual(im.info, {})
            self.assertNotIn("secret-seed", (target / "PROMPT.txt").read_text())
        record = lookup(self.db, "evaluation_tasks", task)
        self.assertEqual(
            set(x["evidence_id"] for x in record["mapping"].values()),
            {self.left, self.right},
        )
        self.assertNotIn("artifact_id", (target / "PROMPT.txt").read_text())

    def test_assessments_and_informed(self):
        task = self.prepare()
        with self.assertRaisesRegex(ValueError, "blind assessment"):
            informed_task(self.db, task, self.root / "informed")
        a = submit(self.db, task, "fixture-1", self.response)
        self.assertEqual(a, submit(self.db, task, "fixture-1", self.response))
        b = submit(self.db, task, "fixture-2", {**self.response, "preference": "B"})
        self.assertNotEqual(a, b)
        informed = informed_task(self.db, task, self.root / "informed")
        record = lookup(self.db, "evaluation_tasks", informed)
        self.assertEqual(set(record["blind_assessments"]), {a, b})
        self.assertEqual(record["differences"]["changes"][0]["input"], "seed")
        with self.assertRaisesRegex(ValueError, "response fields"):
            submit(self.db, informed, "fixture-3", self.response)
        response = {
            **self.response,
            "hypotheses": [
                {
                    "claim": "color may differ with seed",
                    "alternative": "other controls unknown",
                    "test": "repeat fixed controls",
                    "confidence": "low",
                }
            ],
        }
        self.assertTrue(
            submit(self.db, informed, "fixture-3", response).startswith("evaluation:")
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM evaluations").fetchone()[0], 3
        )

    def test_tampering(self):
        Path(self.files[self.left]).write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.prepare()
        self.assertFalse((self.root / "blind").exists())
