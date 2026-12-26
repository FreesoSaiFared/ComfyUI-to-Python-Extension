import copy
import unittest
from comfyui_to_python.experiments.reconstruct import compile_variation
from comfyui_to_python.experiments.lineage import configuration
from comfyui_to_python.generator.parameter_patch import canonical_digest


class ReconstructTest(unittest.TestCase):
    def setUp(self):
        self.base = {
            "8": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": 123,
                    "steps": 22,
                    "cfg": 4.0,
                    "sampler_name": "euler",
                    "scheduler": "normal",
                    "denoise": 0.3,
                },
            }
        }
        self.front = {
            "nodes": [
                {
                    "id": 8,
                    "type": "KSampler",
                    "widgets_values": [123, "fixed", 22, 4.0, "euler", "normal", 0.3],
                }
            ],
            "links": [],
        }
        digest = canonical_digest(
            {"api_prompt": self.base, "frontend_workflow": self.front, "queue_size": 1}
        )
        self.record = {
            "api_prompt": self.base,
            "frontend_workflow": self.front,
            "manifest": {
                "schema": "superfluid.recipe.v1",
                "recipe_sha256": digest,
                "queue_size": 1,
                "patchable_inputs": {"8": list(self.base["8"]["inputs"])},
            },
        }
        self.target = copy.deepcopy(self.base)
        self.target["8"]["inputs"].update(steps=24, denoise=0.35)

    def test_base_bound_and_frontend(self):
        result = compile_variation(self.record, self.target)
        self.assertEqual(result["api_prompt"], self.target)
        self.assertEqual(
            result["frontend_workflow"]["nodes"][0]["widgets_values"],
            [123, "fixed", 24, 4.0, "euler", "normal", 0.35],
        )
        self.assertEqual(self.front["nodes"][0]["widgets_values"][2], 22)
        self.assertEqual(
            result["effective_prompt_sha256"], canonical_digest(self.target)
        )

    def test_no_guess_when_frontend_inconsistent(self):
        self.record["frontend_workflow"]["nodes"][0]["widgets_values"][2] = 99
        self.record["manifest"]["recipe_sha256"] = canonical_digest(
            {"api_prompt": self.base, "frontend_workflow": self.front, "queue_size": 1}
        )
        result = compile_variation(self.record, self.target)
        self.assertIsNone(result["frontend_workflow"])
        self.assertIn("mismatch", result["frontend_status"])

    def test_config_identity_and_patchability(self):
        controls = {
            "runtime_ref": "art:" + "1" * 64,
            "asset_refs": {},
            "input_artifacts": {},
            "selection": {"node_id": "8", "batch_index": 0},
            "seed_policy": "fixed",
        }
        cfg = configuration(
            self.record["manifest"]["recipe_sha256"], self.target, controls
        )
        self.assertEqual(
            compile_variation(self.record, self.target, candidate=cfg)["candidate_id"],
            cfg["id"],
        )
        with self.assertRaisesRegex(ValueError, "identity"):
            compile_variation(
                self.record, self.target, candidate={**cfg, "id": "cfg:wrong"}
            )
        self.record["manifest"]["patchable_inputs"]["8"].remove("steps")
        with self.assertRaisesRegex(ValueError, "non-patchable"):
            compile_variation(self.record, self.target)
