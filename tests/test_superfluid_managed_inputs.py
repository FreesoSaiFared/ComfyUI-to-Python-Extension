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

from PIL import Image
from comfyui_to_python import ComfyUItoPython
from comfyui_to_python.generator.managed_inputs import (
    prepare_managed_inputs,
    verify_managed_inputs,
)
from test_superfluid_output import SaveImage


class LoadImage:
    CATEGORY = "image"
    FUNCTION = "load_image"
    directory = ""
    calls = []

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"image": ("STRING",)}}

    def load_image(self, image):
        self.calls.append(image)
        with Image.open(Path(self.directory) / image) as im:
            return ([im.copy()],)


class ManagedTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.input = self.root / "input"
        self.input.mkdir()
        self.output = self.root / "output"
        self.output.mkdir()
        self.source = self.input / "reference"
        Image.new("RGB", (4, 4), (13, 27, 39)).save(self.source, format="PNG")
        self.graph = {
            "1": {"class_type": "LoadImage", "inputs": {"image": "old.png"}},
            "2": {
                "class_type": "SaveImage",
                "inputs": {"images": ["1", 0], "filename_prefix": "test"},
            },
        }
        code = StringIO()
        ComfyUItoPython(
            workflow=json.dumps(self.graph),
            output_file=code,
            queue_size=1,
            node_class_mappings={"LoadImage": LoadImage, "SaveImage": SaveImage},
        )
        self.script = self.root / "entry.py"
        self.script.write_text(code.getvalue())
        self.ns = {"__name__": "fixture", "__file__": str(self.script)}
        exec(compile(code.getvalue(), str(self.script), "exec"), self.ns)
        self.manifest = self.ns["SUPERFLUID_MANIFEST"]
        self.request = {
            "job_id": "job:01MASJ73JD24J8XYY892XF15X7",
            "input_paths": {"reference": str(self.source)},
            "request": {
                "inputs": {
                    "version": "render.job.v1",
                    "target_service": "svc:python-render",
                    "recipe": {
                        "kind": "python-entrypoint",
                        "artifact_id": "art:"
                        + hashlib.sha256(self.script.read_bytes()).hexdigest(),
                        "recipe_sha256": self.manifest["recipe_sha256"],
                    },
                    "generation_seed": "0",
                    "selection": {"node_id": "2", "batch_index": 0},
                    "input_artifacts": [
                        {
                            "name": "reference",
                            "node_id": "1",
                            "input_name": "image",
                            "artifact_id": "art:"
                            + hashlib.sha256(self.source.read_bytes()).hexdigest(),
                        }
                    ],
                }
            },
        }
        self.context = {
            "managed": True,
            "request": self.request,
            "input_root": str(self.input),
        }

    def test_exact_input_and_rejection(self):
        result, bindings = prepare_managed_inputs(
            self.graph, self.manifest, self.context, "fixed", None, self.script
        )
        self.assertEqual(result["1"]["inputs"]["image"], "reference")
        self.assertEqual(self.graph["1"]["inputs"]["image"], "old.png")
        verify_managed_inputs(self.context, bindings)
        for key, value in (("generation_seed", "1"), ("input_artifacts", [])):
            ctx = copy.deepcopy(self.context)
            ctx["request"]["request"]["inputs"][key] = value
            with self.assertRaises(ValueError):
                prepare_managed_inputs(
                    self.graph, self.manifest, ctx, "fixed", None, self.script
                )
        self.source.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            verify_managed_inputs(self.context, bindings)
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            prepare_managed_inputs(
                self.graph, self.manifest, self.context, "fixed", None, self.script
            )

    def test_generated_script_binds_real_png(self):
        for hook in (
            "bootstrap_comfyui_runtime",
            "add_extra_model_paths",
            "cleanup_comfyui_runtime",
        ):
            self.ns[hook] = lambda *a, **k: None
        req = self.root / "request.json"
        req.write_text(json.dumps(self.request))
        result = self.root / "result.json"
        LoadImage.directory = "previous"
        LoadImage.calls.clear()
        fake = {
            "nodes": SimpleNamespace(NODE_CLASS_MAPPINGS={}),
            "torch": SimpleNamespace(inference_mode=nullcontext),
            "folder_paths": SimpleNamespace(
                get_input_directory=lambda: LoadImage.directory,
                set_input_directory=lambda p: setattr(LoadImage, "directory", p),
            ),
        }
        env = {
            "RENDER_REQUEST": str(req),
            "RENDER_RESULT": str(result),
            "RENDER_OUTPUT_DIR": str(self.output),
            "RENDER_INPUT_DIR": str(self.input),
            "SUPERFLUID_SEED_MODE": "fixed",
            "SUPERFLUID_CAPTURE_CONTROLS": "0",
        }
        with patch.dict(sys.modules, fake), patch.dict(os.environ, env):
            self.ns["main"]()
        self.assertEqual(LoadImage.calls, ["reference"])
        self.assertEqual(LoadImage.directory, "previous")
        row = json.loads(result.read_text())["outputs"][0]
        self.assertEqual(
            row["provenance"]["input_bindings"][0]["artifact_id"],
            self.request["request"]["inputs"]["input_artifacts"][0]["artifact_id"],
        )
        with Image.open(self.output / row["path"]) as im:
            self.assertEqual(im.getpixel((0, 0)), (13, 27, 39))
