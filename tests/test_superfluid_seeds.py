import copy
import json
import os
import sys
import unittest
from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from comfyui_to_python import ComfyUItoPython
from comfyui_to_python.generator.seed_policy import resolve_seed


class SeedSource:
    CATEGORY = "utils"
    FUNCTION = "get"

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"value": ("INT",)}}

    def get(self, value):
        return (value,)


class SeedSink:
    CATEGORY = "sampling"
    FUNCTION = "sample"
    received = []

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {"seed": ("INT",), "noise_seed": ("STRING",)},
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    def sample(self, seed, noise_seed, prompt, extra_pnginfo):
        self.received.append(
            (seed, noise_seed, copy.deepcopy(prompt), copy.deepcopy(extra_pnginfo))
        )
        return ()


class SeedPolicyTest(unittest.TestCase):
    def test_bounds_and_types(self):
        for value in (0, 2**64 - 1, "0", str(2**64 - 1)):
            self.assertEqual(resolve_seed(value), int(value))
            self.assertEqual(resolve_seed(value, as_string=True), str(int(value)))
        for value in (-1, 2**64, "abc", True, 1.5, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_seed(value)
        with patch("random.getrandbits", return_value=2**64 - 1):
            self.assertEqual(resolve_seed(0, randomize=True), 2**64 - 1)

    def test_generated_execution_fixed_random_and_linked(self):
        workflow = {
            "1": {"class_type": "SeedSource", "inputs": {"value": 2**64 - 1}},
            "2": {
                "class_type": "SeedSink",
                "inputs": {"seed": ["1", 0], "noise_seed": "0"},
            },
        }
        output = StringIO()
        ComfyUItoPython(
            workflow=json.dumps(workflow),
            output_file=output,
            queue_size=2,
            node_class_mappings={"SeedSource": SeedSource, "SeedSink": SeedSink},
        )
        ns = {"__name__": "generated_test"}
        exec(compile(output.getvalue(), "fixture.py", "exec"), ns)
        for hook in (
            "bootstrap_comfyui_runtime",
            "add_extra_model_paths",
            "cleanup_comfyui_runtime",
        ):
            ns[hook] = lambda *a, **k: None
        fake_modules = {
            "nodes": SimpleNamespace(NODE_CLASS_MAPPINGS={}),
            "torch": SimpleNamespace(inference_mode=nullcontext),
        }
        SeedSink.received.clear()
        with (
            patch.dict(sys.modules, fake_modules),
            patch.dict(os.environ, {"SUPERFLUID_SEED_MODE": "fixed"}),
        ):
            ns["main"]()
        self.assertEqual(len(SeedSink.received), 2)
        for index, (seed, noise, prompt, metadata) in enumerate(SeedSink.received):
            self.assertEqual(seed, 2**64 - 1)
            self.assertEqual(noise, "0")
            self.assertEqual(prompt["2"]["inputs"]["seed"], ["1", 0])
            self.assertEqual(prompt["2"]["inputs"]["noise_seed"], "0")
            sf = metadata["superfluid"]
            self.assertEqual(sf["iteration"], index)
            self.assertEqual(
                sf["realized_seeds"], {"2": {"seed": str(2**64 - 1), "noise_seed": "0"}}
            )
        fixed_execution = SeedSink.received[0][3]["superfluid"]["execution_id"]
        SeedSink.received.clear()
        with (
            patch.dict(sys.modules, fake_modules),
            patch.dict(os.environ, {"SUPERFLUID_SEED_MODE": "random"}),
            patch("random.getrandbits", side_effect=[11, 12]),
        ):
            ns["main"]()
        self.assertEqual(
            [(x[0], x[1]) for x in SeedSink.received],
            [(2**64 - 1, "11"), (2**64 - 1, "12")],
        )
        self.assertNotEqual(
            fixed_execution, SeedSink.received[0][3]["superfluid"]["execution_id"]
        )
        self.assertEqual(
            SeedSink.received[1][3]["superfluid"]["realized_seeds"]["2"]["noise_seed"],
            "12",
        )
        with (
            patch.dict(os.environ, {"SUPERFLUID_SEED_MODE": "bad"}),
            self.assertRaisesRegex(ValueError, "must be fixed or random"),
        ):
            ns["main"]()
