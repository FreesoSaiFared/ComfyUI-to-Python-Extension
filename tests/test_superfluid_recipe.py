import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from comfyui_to_python.generator.model import GenerationPlan
from comfyui_to_python.generator.render import WorkflowRenderer
from tools.read_recipe import read_recipe


class RecipeRoundtripTest(unittest.TestCase):
    def test_roundtrip_and_unique_export(self):
        api = {"1": {"class_type": "Test", "inputs": {"seed": 123, "text": "test"}}}
        frontend = {"nodes": [{"id": 1, "type": "Test"}], "links": []}
        plan = GenerationPlan({}, [], [], api, frontend, 2, False)
        with tempfile.TemporaryDirectory() as d:
            first, second = [Path(d) / n for n in ("one.py", "two.py")]
            first.write_text(WorkflowRenderer().render(plan))
            second.write_text(WorkflowRenderer().render(plan))
            a, b = read_recipe(first), read_recipe(second)
            self.assertEqual(a["api_prompt"], api)
            self.assertEqual(a["frontend_workflow"], frontend)
            self.assertEqual(
                a["manifest"]["recipe_sha256"], b["manifest"]["recipe_sha256"]
            )
            self.assertNotEqual(a["manifest"]["script_id"], b["manifest"]["script_id"])
            for flag, expected in (
                ("--superfluid-export-api", api),
                ("--superfluid-export-comfy", frontend),
                ("--superfluid-describe", a["manifest"]),
            ):
                output = subprocess.check_output(
                    [sys.executable, "-I", str(first), flag], text=True
                )
                self.assertEqual(json.loads(output), expected)
            first.write_text(first.read_text().replace('"seed": 123', '"seed": 456'))
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                read_recipe(first)

    def test_api_only(self):
        plan = GenerationPlan(
            {}, [], [], {"1": {"class_type": "Test", "inputs": {}}}, None, 1, False
        )
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "api.py"
            path.write_text(WorkflowRenderer().render(plan))
            self.assertIsNone(read_recipe(path)["frontend_workflow"])
            proc = subprocess.run(
                [sys.executable, "-I", str(path), "--superfluid-export-comfy"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("Frontend workflow unavailable", proc.stderr)
