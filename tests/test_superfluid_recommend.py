import copy
import json
import tempfile
import unittest
from pathlib import Path

from comfyui_to_python.experiments.lineage import Lineage
from comfyui_to_python.experiments.recommend import recommend, evaluation_context
from comfyui_to_python.experiments.evaluation import initialize, store_task, submit


class RecommendationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Lineage(self.root / "graph.sqlite")
        self.addCleanup(self.store.close)
        self.controls = {
            "runtime_ref": "art:" + "1" * 64,
            "asset_refs": {"model": "art:" + "2" * 64},
            "input_artifacts": {},
            "selection": {"node_id": "2", "batch_index": 0},
            "seed_policy": "fixed",
        }
        self.a = {
            "1": {
                "class_type": "Sampler",
                "inputs": {"seed": 9, "steps": 8, "cfg": 1.0, "sampler_name": "euler"},
            },
            "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
        }
        self.b = copy.deepcopy(self.a)
        self.b["1"]["inputs"].update(steps=16, cfg=2.0, sampler_name="dpmpp")
        self.aid = self.store.add_config("a" * 64, self.a, self.controls)
        self.bid = self.store.add_config("a" * 64, self.b, self.controls)
        self.file = self.root / "bytes.bin"
        self.file.write_bytes(b"source")
        self.oa = self.store.observe(self.aid, self.file, "art:" + "3" * 64, "exec-a")
        self.file.write_bytes(b"target")
        self.ob = self.store.observe(self.bid, self.file, "art:" + "4" * 64, "exec-b")

    def test_rank_and_no_writes(self):
        before = self.store.graph()
        result = recommend(self.store, self.aid, self.bid)
        self.assertEqual(len(result["candidates"]), 6)
        self.assertEqual(len(result["candidates"][0]["changes_from_source"]), 1)
        self.assertEqual(len(result["replicate_recommendations"]), 2)
        self.assertFalse(result["dispatch"])
        self.assertEqual(before, self.store.graph())
        self.assertTrue(
            all(c["quality_prediction"] is None for c in result["candidates"])
        )
        candidate = result["candidates"][0]["configuration"]
        cid = self.store.add_config(
            candidate["recipe_sha256"], candidate["api_prompt"], candidate["controls"]
        )
        self.store.observe(cid, self.file, "art:" + "5" * 64, "exec-c")
        second = recommend(self.store, self.aid, self.bid)
        self.assertEqual(len(second["candidates"]), 5)
        self.assertGreaterEqual(second["candidates"][0]["potential_comparisons"], 2)

    def test_evaluations_preserved_and_oriented(self):
        initialize(self.store.db)
        task = {
            "schema": "superfluid.evaluation-task.v1",
            "phase": "blind",
            "objective": "detail",
            "mapping": {
                "A": {"artifact_id": self.ob["artifact_id"]},
                "B": {"artifact_id": self.oa["artifact_id"]},
            },
        }
        key = store_task(self.store.db, task)
        response = {
            "observations": [
                {"image": "A", "location": "center", "description": "fixture"}
            ],
            "preference": "A",
            "reason": "fixture",
            "limitations": [],
        }
        submit(self.store.db, key, "one", response)
        submit(self.store.db, key, "two", {**response, "preference": "B"})
        result = recommend(self.store, self.aid, self.bid)
        self.assertEqual(
            {e["preference"] for e in result["evaluation_context"]},
            {"source", "target"},
        )
        self.assertEqual(
            evaluation_context(
                self.store.db, {self.oa["artifact_id"]}, {self.oa["artifact_id"]}
            ),
            [],
        )

    def test_unobserved_and_stratum_rejection(self):
        graph = copy.deepcopy(self.a)
        graph["1"]["inputs"]["steps"] = 22
        cid = self.store.add_config("a" * 64, graph, self.controls)
        with self.assertRaisesRegex(ValueError, "Observed"):
            recommend(self.store, self.aid, cid)
        with self.assertRaisesRegex(ValueError, "Limit"):
            recommend(self.store, self.aid, self.bid, 0)
        changed = {**self.controls, "runtime_ref": "art:" + "6" * 64}
        oid = self.store.add_config("a" * 64, self.b, changed)
        self.store.observe(oid, self.file, "art:" + "7" * 64, "exec-other")
        with self.assertRaisesRegex(ValueError, "strata"):
            recommend(self.store, self.aid, oid)
