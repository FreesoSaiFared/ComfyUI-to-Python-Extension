import copy
import json
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from comfyui_to_python import ComfyUItoPython
from comfyui_to_python.generator.parameter_patch import (
    apply_parameter_patch,
    canonical_digest,
)


class Source:
    CATEGORY = "utils"
    FUNCTION = "get"

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"value": ("INT",)}}

    def get(self, value):
        return (value,)


class Sink:
    CATEGORY = "sampling"
    FUNCTION = "sample"
    received = []

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {"steps": ("INT",), "seed": ("STRING",), "source": ("INT",)},
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    def sample(self, steps, seed, source, prompt, extra_pnginfo):
        self.received.append(
            (steps, seed, source, copy.deepcopy(prompt), copy.deepcopy(extra_pnginfo))
        )
        return ()


class PatchTest(unittest.TestCase):
    def setUp(self):
        self.api = {
            "1": {"class_type": "Source", "inputs": {"value": 4}},
            "2": {
                "class_type": "Sink",
                "inputs": {"steps": 8, "seed": "0", "source": ["1", 0]},
            },
        }
        self.frontend = {"nodes": [{"id": 2}], "links": []}
        self.recipe = {
            "api_prompt": self.api,
            "frontend_workflow": self.frontend,
            "queue_size": 1,
        }
        self.manifest = {"recipe_sha256": canonical_digest(self.recipe)}
        self.allowed = {"1": ["value"], "2": ["steps", "seed"]}
        self.patch = {
            "schema": "superfluid.patch.v1",
            "base_recipe_sha256": self.manifest["recipe_sha256"],
            "changes": [
                {"node": "2", "input": "steps", "before": 8, "after": 16},
                {"node": "2", "input": "seed", "before": "0", "after": str(2**64 - 1)},
                {"node": "1", "input": "value", "before": 4, "after": 5},
            ],
        }

    def test_patch_atomic_and_ordered(self):
        effective, changes = apply_parameter_patch(
            self.recipe, self.manifest, self.allowed, self.patch
        )
        self.assertEqual(effective["2"]["inputs"]["steps"], 16)
        self.assertEqual(effective["2"]["inputs"]["source"], ["1", 0])
        self.assertEqual(self.api["2"]["inputs"]["steps"], 8)
        self.assertEqual(
            [(x["node"], x["input"]) for x in changes],
            [("1", "value"), ("2", "seed"), ("2", "steps")],
        )

    def test_rejections(self):
        mutations = [
            ("base_recipe_sha256", "0" * 64),
            ("changes", []),
            ("changes", [self.patch["changes"][0]] * 2),
            (
                "changes",
                [
                    {
                        "node": "2",
                        "input": "source",
                        "before": ["1", 0],
                        "after": ["2", 0],
                    }
                ],
            ),
            ("changes", [{"node": "2", "input": "steps", "before": 8, "after": True}]),
            ("changes", [{"node": "2", "input": "steps", "before": 9, "after": 16}]),
            ("changes", [{"node": "2", "input": "steps", "before": 8, "after": 8}]),
            (
                "changes",
                [{"node": "2", "input": "seed", "before": "0", "after": str(2**64)}],
            ),
        ]
        for field, value in mutations:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                apply_parameter_patch(
                    self.recipe,
                    self.manifest,
                    self.allowed,
                    {**self.patch, field: value},
                )
        self.assertEqual(self.api["2"]["inputs"]["steps"], 8)

    def test_generated_execution_and_original_restore(self):
        output = StringIO()
        ComfyUItoPython(
            workflow=json.dumps(self.api),
            frontend_workflow=self.frontend,
            output_file=output,
            queue_size=1,
            node_class_mappings={"Source": Source, "Sink": Sink},
        )
        ns = {"__name__": "generated_patch_test"}
        exec(compile(output.getvalue(), "fixture.py", "exec"), ns)
        self.assertEqual(ns["SUPERFLUID_MANIFEST"]["patchable_inputs"], self.allowed)
        for hook in (
            "bootstrap_comfyui_runtime",
            "add_extra_model_paths",
            "cleanup_comfyui_runtime",
        ):
            ns[hook] = lambda *a, **k: None
        fake = {
            "nodes": SimpleNamespace(NODE_CLASS_MAPPINGS={}),
            "torch": SimpleNamespace(inference_mode=nullcontext),
        }
        Sink.received.clear()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "patch.json"
            path.write_text(json.dumps(self.patch))
            with (
                patch.dict(sys.modules, fake),
                patch.dict(
                    os.environ,
                    {
                        "SUPERFLUID_PATCH_FILE": str(path),
                        "SUPERFLUID_SEED_MODE": "fixed",
                    },
                ),
            ):
                ns["main"]()
            steps, seed, source, graph, meta = Sink.received[-1]
            self.assertEqual((steps, seed, source), (16, str(2**64 - 1), 5))
            self.assertEqual(
                meta["superfluid"]["effective_prompt_sha256"], canonical_digest(graph)
            )
            self.assertNotIn("workflow", meta)
            self.assertEqual(ns["build_workflow"](), self.api)
            with (
                patch.dict(sys.modules, fake),
                patch.dict(
                    os.environ,
                    {"SUPERFLUID_PATCH_FILE": "", "SUPERFLUID_SEED_MODE": "fixed"},
                ),
            ):
                ns["main"]()
            self.assertEqual(Sink.received[-1][:3], (8, "0", 4))
            self.assertEqual(Sink.received[-1][4]["workflow"], self.frontend)
