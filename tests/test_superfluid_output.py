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

from PIL import Image, PngImagePlugin

from comfyui_to_python import ComfyUItoPython
from comfyui_to_python.generator.output_receipt import (
    output_context,
    save_receipt_outputs,
)


class PixelSource:
    CATEGORY = "sampling"
    FUNCTION = "sample"

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"seed": ("INT",)}}

    def sample(self, seed):
        return ([Image.new("RGB", (4, 4), (seed % 256, 1, 2)) for _ in range(2)],)


class SaveImage:
    CATEGORY = "image"
    FUNCTION = "save_images"
    output_dir = None

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {"images": ("IMAGE",), "filename_prefix": ("STRING",)},
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    def save_images(self, images, filename_prefix, prompt, extra_pnginfo):
        results = []
        for i, image in enumerate(images):
            name = f"{filename_prefix}-{i}.png"
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text("prompt", json.dumps(prompt))
            metadata.add_text("superfluid", json.dumps(extra_pnginfo["superfluid"]))
            image.save(Path(self.output_dir) / name, pnginfo=metadata)
            results.append({"filename": name, "subfolder": "", "type": "output"})
        return {"ui": {"images": results}, "result": (images,)}


class OutputTest(unittest.TestCase):
    def test_managed_generated_script_receipts(self):
        graph = {
            "1": {"class_type": "PixelSource", "inputs": {"seed": 3299}},
            "2": {
                "class_type": "SaveImage",
                "inputs": {"images": ["1", 0], "filename_prefix": "test"},
            },
        }
        code = StringIO()
        ComfyUItoPython(
            workflow=json.dumps(graph),
            output_file=code,
            queue_size=1,
            node_class_mappings={"PixelSource": PixelSource, "SaveImage": SaveImage},
        )
        ns = {"__name__": "generated_output_test"}
        exec(compile(code.getvalue(), "fixture.py", "exec"), ns)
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
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "input").mkdir()
            script = root / "entry.py"
            script.write_text(code.getvalue())
            ns["__file__"] = str(script)
            script_artifact = (
                "art:" + __import__("hashlib").sha256(script.read_bytes()).hexdigest()
            )
            output_dir = root / "output"
            output_dir.mkdir()
            request = root / "request.json"
            result = root / "result.json"
            job = "job:01MASJ73JD24J8XYY892XF15X7"
            artifact = "art:" + "a" * 64
            request.write_text(
                json.dumps(
                    {
                        "job_id": job,
                        "input_paths": {},
                        "request": {
                            "inputs": {
                                "target_service": "svc:python-render",
                                "version": "render.job.v1",
                                "generation_seed": "3299",
                                "input_artifacts": [],
                                "recipe": {
                                    "artifact_id": script_artifact,
                                    "kind": "python-entrypoint",
                                    "recipe_sha256": ns["SUPERFLUID_MANIFEST"][
                                        "recipe_sha256"
                                    ],
                                },
                                "selection": {"node_id": "2", "batch_index": 1},
                            }
                        },
                    }
                )
            )
            env = {
                "RENDER_INPUT_DIR": str(root / "input"),
                "RENDER_REQUEST": str(request),
                "RENDER_OUTPUT_DIR": str(output_dir),
                "RENDER_RESULT": str(result),
                "SUPERFLUID_SEED_MODE": "fixed",
            }
            with patch.dict(sys.modules, fake), patch.dict(os.environ, env):
                ns["main"]()
            records = json.loads(result.read_text())["outputs"]
            self.assertEqual(len(records), 2)
            for i, row in enumerate(records):
                path = output_dir / row["path"]
                self.assertEqual(
                    row["artifact_id"],
                    "art:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                )
                self.assertEqual(row["byte_count"], path.stat().st_size)
                self.assertEqual(
                    (row["node_id"], row["batch_index"], row["seed"]), ("2", i, "3299")
                )
                self.assertEqual(row["provenance"]["job_id"], job)
                self.assertEqual(row["provenance"]["workflow_ref"], script_artifact)
                with Image.open(path) as image:
                    self.assertEqual(
                        json.loads(image.info["superfluid"])["job_id"], job
                    )
                    self.assertEqual(json.loads(image.info["prompt"]), graph)
            self.assertEqual(
                records[0]["provenance"]["execution_id"],
                records[1]["provenance"]["execution_id"],
            )

    def test_context_and_path_rejections(self):
        with (
            patch.dict(
                os.environ,
                {
                    "RENDER_REQUEST": "/does-not-exist",
                    "RENDER_RESULT": "",
                    "RENDER_OUTPUT_DIR": "",
                },
            ),
            self.assertRaisesRegex(ValueError, "Incomplete"),
        ):
            output_context(1)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "Invalid output path"):
                save_receipt_outputs(
                    "2",
                    {"ui": {"images": [{"type": "output", "filename": "../bad.png"}]}},
                    d,
                    {"2": {"inputs": {}}},
                    {"superfluid": {"realized_seeds": {}}},
                    [],
                    {"managed": False},
                )
