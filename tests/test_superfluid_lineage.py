import copy
import tempfile
import unittest
from pathlib import Path

from comfyui_to_python.experiments.lineage import Lineage, scalar_delta


class LineageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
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
                "inputs": {"seed": 9, "steps": 8, "sampler_name": "euler", "cfg": 1.0},
            },
            "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0]}},
        }
        self.d = copy.deepcopy(self.a)
        self.d["1"]["inputs"].update(steps=16, sampler_name="dpmpp", cfg=2.0)
        self.aid = self.store.add_config("a" * 64, self.a, self.controls)
        self.did = self.store.add_config("a" * 64, self.d, self.controls)
        self.evidence = "art:" + "3" * 64
        self.image = self.root / "image.bin"
        self.image.write_bytes(b"fixture bytes")
        self.oa = self.store.observe(self.aid, self.image, self.evidence, "exec-a")
        self.od = self.store.observe(self.did, self.image, self.evidence, "exec-d")

    def test_intermediate_cube_and_promotion(self):
        edge = self.store.link(self.aid, self.did)
        self.assertEqual(len(edge["changes"]), 3)
        candidates = self.store.missing_intermediates(self.aid, self.did)
        self.assertEqual(len(candidates), 6)
        self.assertEqual([len(c["changes"]) for c in candidates], [1, 1, 1, 2, 2, 2])
        self.assertEqual(len({c["config_id"] for c in candidates}), 6)
        self.assertEqual(len(self.store.graph()["observations"]), 2)
        cid = candidates[0]["config_id"]
        self.store.observe(cid, self.image, self.evidence, "exec-b")
        self.assertEqual(len(self.store.missing_intermediates(self.aid, self.did)), 5)
        self.assertEqual(len(self.store.graph()["configurations"]), 8)

    def test_observation_identity_replay_and_reopen(self):
        again = self.store.observe(self.aid, self.image, self.evidence, "exec-a")
        self.assertEqual(again, self.oa)
        repeat = self.store.observe(
            self.aid, self.image, self.evidence, "exec-a-repeat"
        )
        self.assertNotEqual(repeat["id"], self.oa["id"])
        self.assertEqual(repeat["artifact_id"], self.oa["artifact_id"])
        reopened = Lineage(self.root / "graph.sqlite")
        try:
            self.assertEqual(len(reopened.observations(self.aid)), 2)
        finally:
            reopened.close()

    def test_control_and_topology_rejections(self):
        other = {**self.controls, "runtime_ref": "art:" + "4" * 64}
        oid = self.store.add_config("a" * 64, self.d, other)
        with self.assertRaisesRegex(ValueError, "strata"):
            self.store.link(self.aid, oid)
        altered = copy.deepcopy(self.a)
        altered["2"]["inputs"]["images"] = ["2", 0]
        with self.assertRaisesRegex(ValueError, "Non-scalar"):
            scalar_delta(self.a, altered)
        with self.assertRaisesRegex(ValueError, "Observed"):
            self.store.missing_intermediates(self.aid, oid)

    def test_explicit_derivation(self):
        self.store.link(self.aid, self.did)
        self.assertEqual(self.store.graph()["derivations"], [])
        self.store.derive(self.oa["id"], self.od["id"], self.evidence)
        self.store.derive(self.oa["id"], self.od["id"], self.evidence)
        with self.assertRaisesRegex(ValueError, "Cyclic"):
            self.store.derive(self.od["id"], self.oa["id"], self.evidence)
        self.assertEqual(len(self.store.graph()["derivations"]), 1)
