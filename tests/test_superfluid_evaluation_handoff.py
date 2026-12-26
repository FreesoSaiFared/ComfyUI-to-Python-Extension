import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from PIL import Image

from comfyui_to_python.experiments.evaluation import (
    initialize,
    lookup,
    store_task,
    submit,
    informed_task,
)
from comfyui_to_python.experiments.evaluation_handoff import (
    prepare_selection,
    informed_assessments,
)
from comfyui_to_python.experiments.gallery import build_gallery
from comfyui_to_python.experiments.ingest import direct_png, record_evidence


class HandoffTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = sqlite3.connect(self.root / "db.sqlite")
        self.addCleanup(self.db.close)
        initialize(self.db)
        files = {}
        items = []
        for i in range(2):
            p = self.root / f"{i}.png"
            Image.new("RGB", (4, 4), (i, 0, 0)).save(p)
            row = direct_png(p)
            key = record_evidence(self.db, row)
            files[key] = str(p)
            items.append({"evidence_id": key, "artifact_id": row["artifact_id"]})
        self.gallery = self.root / "gallery"
        build_gallery(self.root / "db.sqlite", self.gallery, files)
        self.req = {
            "schema": "superfluid.evaluation-selection.v1",
            "left": items[0],
            "right": items[1],
            "objective": "Compare detail",
        }

    def test_selection_and_private_blind(self):
        key = prepare_selection(self.db, self.req, self.gallery, self.root / "blind")
        task = lookup(self.db, "evaluation_tasks", key)
        self.assertEqual(
            {v["evidence_id"] for v in task["mapping"].values()},
            {self.req[s]["evidence_id"] for s in ("left", "right")},
        )
        self.assertEqual(informed_assessments(self.db), {})
        self.assertEqual(
            sorted(p.name for p in (self.root / "blind").iterdir()),
            ["A.png", "B.png", "PROMPT.txt", "task-id.txt"],
        )

    def test_tamper_and_unknown_identity(self):
        wrong = {
            **self.req,
            "left": {**self.req["left"], "artifact_id": "art:" + "0" * 64},
        }
        with self.assertRaisesRegex(ValueError, "stored evidence"):
            prepare_selection(self.db, wrong, self.gallery, self.root / "bad")
        p = self.gallery / "images" / (self.req["left"]["artifact_id"][4:] + ".png")
        p.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            prepare_selection(self.db, self.req, self.gallery, self.root / "bad")
        self.assertFalse((self.root / "bad").exists())

    def test_informed_orientation(self):
        key = prepare_selection(self.db, self.req, self.gallery, self.root / "blind")
        task = lookup(self.db, "evaluation_tasks", key)
        response = {
            "observations": [
                {"image": "A", "location": "center", "description": "fixture"}
            ],
            "preference": "A",
            "reason": "fixture",
            "limitations": [],
        }
        submit(self.db, key, "fixture-blind", response)
        self.assertEqual(informed_assessments(self.db), {})
        informed = informed_task(self.db, key, self.root / "informed")
        submit(self.db, informed, "fixture-informed", {**response, "hypotheses": []})
        a, b = [task["mapping"][s]["evidence_id"] for s in ("A", "B")]
        records = informed_assessments(self.db)
        self.assertEqual(json.loads(records[a + "|" + b])[0]["preference"], "left")
        self.assertEqual(
            json.loads(records[b + "|" + a])[0]["observations"][0]["image"], "right"
        )
        self.assertNotIn("fixture-blind", json.dumps(records))
