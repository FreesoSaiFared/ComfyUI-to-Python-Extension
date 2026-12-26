"""Exercise the actual exporter HTTP handler without starting ComfyUI."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.read_recipe import read_recipe
from test_superfluid_output import PixelSource, SaveImage


class Request:
    def __init__(self, value):
        self.value = value

    async def json(self):
        return self.value


class RouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_extension_handler(self):
        graph = {
            "1": {"class_type": "PixelSource", "inputs": {"seed": 3299}},
            "2": {
                "class_type": "SaveImage",
                "inputs": {
                    "images": ["1", 0],
                    "filename_prefix": "fixture",
                },
            },
        }
        frontend = {"nodes": [], "links": []}
        routes = {}

        def post(path):
            def register(handler):
                self.assertNotIn(path, routes)
                routes[path] = handler
                return handler

            return register

        fake_server = SimpleNamespace(
            PromptServer=SimpleNamespace(
                instance=SimpleNamespace(routes=SimpleNamespace(post=post))
            )
        )
        fake_nodes = SimpleNamespace(
            NODE_CLASS_MAPPINGS={"PixelSource": PixelSource, "SaveImage": SaveImage}
        )
        entry = Path(__file__).resolve().parents[1] / "__init__.py"
        spec = importlib.util.spec_from_file_location(
            "fixture_exporter_extension", entry
        )
        module = importlib.util.module_from_spec(spec)
        with (
            patch.dict(sys.modules, {"server": fake_server, "nodes": fake_nodes}),
            patch.dict(os.environ, {"COMFYUI_PATH": "/nonexistent-fixture-path"}),
            patch.object(sys, "path", list(sys.path)),
        ):
            spec.loader.exec_module(module)
            self.assertEqual(set(routes), {"/saveasscript"})
            self.assertEqual(module.WEB_DIRECTORY, "js")
            response = await routes["/saveasscript"](
                Request(
                    {
                        "name": "fixture.py",
                        "workflow": json.dumps(graph),
                        "frontend_workflow": frontend,
                    }
                )
            )
            self.assertEqual(response.status, 200, response.text)
            compile(response.text, "generated.py", "exec")
            with tempfile.TemporaryDirectory() as d:
                script = Path(d) / "generated.py"
                script.write_text(response.text)
                data = read_recipe(script)
            self.assertEqual(data["api_prompt"], graph)
            self.assertEqual(data["frontend_workflow"], frontend)
            self.assertIn("seed_mode", response.text)
            self.assertIn("prepare_managed_inputs", response.text)
