import copy
import hashlib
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
from test_superfluid_patch import Source, Sink
from tools.read_recipe import read_recipe
from tools.materialize_variation import materialize


class MaterializeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = {
            "1": {"class_type": "Source", "inputs": {"value": 4}},
            "2": {
                "class_type": "Sink",
                "inputs": {"steps": 8, "seed": "0", "source": ["1", 0]},
            },
        }
        code = StringIO()
        ComfyUItoPython(
            workflow=json.dumps(self.base),
            output_file=code,
            queue_size=1,
            node_class_mappings={"Source": Source, "Sink": Sink},
        )
        self.source = self.root / "source.py"
        self.source.write_text(code.getvalue())
        self.target = copy.deepcopy(self.base)
        self.target["2"]["inputs"]["steps"] = 16
        self.target["1"]["inputs"]["value"] = 5

    def test_materialized_execution(self):
        original = self.source.read_bytes()
        output, receipt = materialize(self.source, self.target)
        path = self.root / "entry.py"
        path.write_bytes(output)
        original_record = read_recipe(self.source)
        record = read_recipe(path)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(record["api_prompt"], self.target)
        self.assertNotEqual(
            record["manifest"]["script_id"], original_record["manifest"]["script_id"]
        )
        self.assertNotEqual(
            record["manifest"]["recipe_sha256"],
            original_record["manifest"]["recipe_sha256"],
        )
        self.assertEqual(
            receipt["script_artifact"], "art:" + hashlib.sha256(output).hexdigest()
        )
        ns = {"__name__": "fixture"}
        exec(compile(output, str(path), "exec"), ns)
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
        with (
            patch.dict(sys.modules, fake),
            patch.dict(
                os.environ,
                {"SUPERFLUID_PATCH_FILE": "", "SUPERFLUID_SEED_MODE": "fixed"},
            ),
        ):
            ns["main"]()
        self.assertEqual(Sink.received[-1][:3], (16, "0", 5))
        self.assertEqual(
            Sink.received[-1][4]["superfluid"]["materialized_from"],
            receipt["materialized_from"],
        )

    def test_reject_older_helpers_and_unbound_runtime_lookup(self):
        original = self.source.read_text()
        self.source.write_text(
            original.replace(
                "def prepare_managed_inputs(", "def old_prepare_managed_inputs(", 1
            )
        )
        with self.assertRaises(ValueError):
            materialize(self.source, self.target)
        self.source.write_text(original.replace('prompt["2"]["inputs"]["steps"]', "8"))
        with self.assertRaisesRegex(ValueError, "runtime prompt lookup"):
            materialize(self.source, self.target)
