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
from comfyui_to_python.generator.control_capture import (
    capture_control_plan,
    snapshot_controls,
    finish_control_capture,
    control_file_identity,
)
from comfyui_to_python.generator.parameter_patch import canonical_digest
from test_superfluid_output import PixelSource, SaveImage


class ControlTest(unittest.TestCase):
    def test_hash_and_change(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "model.bin"
            file.write_bytes(b"weights")
            plan = {
                "files": {
                    "runtime": {},
                    "assets": {"1:model": str(file)},
                    "inputs": {},
                },
                "runtime": {"python": "fixture"},
                "gaps": [],
            }
            before = snapshot_controls(plan)
            evidence = finish_control_capture(before, snapshot_controls(plan))
            self.assertEqual(
                evidence["asset_refs"]["1:model"],
                "art:" + hashlib.sha256(b"weights").hexdigest(),
            )
            self.assertEqual(
                evidence["runtime_ref"],
                "art:" + canonical_digest(evidence["runtime_manifest"]),
            )
            self.assertEqual(
                evidence["status"], "resolved_files_stable_partial_coverage"
            )
            file.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "changed during execution"):
                finish_control_capture(before, snapshot_controls(plan))

    def test_known_bindings_and_unresolved_dependencies(self):
        with tempfile.TemporaryDirectory() as d:
            model = Path(d) / "model.gguf"
            model.write_bytes(b"model")
            image = Path(d) / "image.png"
            image.write_bytes(b"image")
            requested = []

            def resolve(category, value):
                requested.append((category, value))
                return str(model) if value == model.name else None

            folder = SimpleNamespace(
                get_full_path=resolve, get_annotated_filepath=lambda value: str(image)
            )
            graph = {
                "1": {
                    "class_type": "UnetLoaderGGUF",
                    "inputs": {"unet_name": model.name},
                },
                "2": {"class_type": "LoadImage", "inputs": {"image": image.name}},
                "3": {
                    "class_type": "UnknownLoader",
                    "inputs": {"model_name": "unknown"},
                },
                "4": {"class_type": "VAELoader", "inputs": {"vae_name": "missing"}},
            }
            plan = capture_control_plan(
                graph,
                {
                    k: PixelSource
                    for k in (
                        "UnetLoaderGGUF",
                        "LoadImage",
                        "UnknownLoader",
                        "VAELoader",
                    )
                },
                folder,
                SimpleNamespace(),
            )
            evidence = finish_control_capture(
                snapshot_controls(plan), snapshot_controls(plan)
            )
            self.assertIn(("unet", model.name), requested)
            self.assertEqual(
                evidence["input_artifacts"]["2:image"],
                "art:" + hashlib.sha256(b"image").hexdigest(),
            )
            self.assertIn("1:unet_name", evidence["asset_refs"])
            self.assertEqual(
                {row.get("node") for row in plan["gaps"] if "node" in row}, {"3", "4"}
            )

    def test_generated_receipt_capture(self):
        graph = {
            "1": {"class_type": "PixelSource", "inputs": {"seed": 7}},
            "2": {
                "class_type": "SaveImage",
                "inputs": {"images": ["1", 0], "filename_prefix": "test"},
            },
        }
        code = StringIO()
        mappings = {"PixelSource": PixelSource, "SaveImage": SaveImage}
        ComfyUItoPython(
            workflow=json.dumps(graph),
            output_file=code,
            queue_size=1,
            node_class_mappings=mappings,
        )
        ns = {"__name__": "generated_control_test"}
        exec(compile(code.getvalue(), "fixture.py", "exec"), ns)
        for hook in (
            "bootstrap_comfyui_runtime",
            "add_extra_model_paths",
            "cleanup_comfyui_runtime",
        ):
            ns[hook] = lambda *a, **k: None
        fake = {
            "nodes": SimpleNamespace(NODE_CLASS_MAPPINGS=mappings),
            "torch": SimpleNamespace(inference_mode=nullcontext),
            "folder_paths": SimpleNamespace(),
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
            out = root / "output"
            out.mkdir()
            req = root / "request.json"
            result = root / "result.json"
            req.write_text(
                json.dumps(
                    {
                        "job_id": "job:01MASJ73JD24J8XYY892XF15X7",
                        "input_paths": {},
                        "request": {
                            "inputs": {
                                "target_service": "svc:python-render",
                                "version": "render.job.v1",
                                "generation_seed": "7",
                                "input_artifacts": [],
                                "recipe": {
                                    "artifact_id": script_artifact,
                                    "kind": "python-entrypoint",
                                    "recipe_sha256": ns["SUPERFLUID_MANIFEST"][
                                        "recipe_sha256"
                                    ],
                                },
                                "selection": {"node_id": "2", "batch_index": 0},
                            }
                        },
                    }
                )
            )
            env = {
                "RENDER_INPUT_DIR": str(root / "input"),
                "RENDER_REQUEST": str(req),
                "RENDER_OUTPUT_DIR": str(out),
                "RENDER_RESULT": str(result),
                "SUPERFLUID_CAPTURE_CONTROLS": "1",
                "SUPERFLUID_SEED_MODE": "fixed",
            }
            with patch.dict(sys.modules, fake), patch.dict(os.environ, env):
                ns["main"]()
            rows = json.loads(result.read_text())["outputs"]
            self.assertEqual(len(rows), 2)
            e = rows[0]["provenance"]["control_evidence"]
            self.assertEqual(e["status"], "resolved_files_stable_partial_coverage")
            self.assertEqual(e, rows[1]["provenance"]["control_evidence"])
            self.assertIn("node:SaveImage", e["runtime_manifest"]["files"])
