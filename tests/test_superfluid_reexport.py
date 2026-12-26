import ast
import tempfile
import unittest
from pathlib import Path

from tools.reexport_resident import reexport
from tools.read_recipe import read_recipe

LEGACY = """
def build_workflow():
    return {"1": {"class_type": "PixelSource", "inputs": {"seed": 123}},
            "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0], "filename_prefix": "test"}}}

def build_extra_pnginfo():
    return {"workflow": {"nodes": []}}

def main():
    pixelsource = NODE_CLASS_MAPPINGS["PixelSource"]()
    saveimage = SaveImage()
    for q in range(1):
        node_1_seed = prompt["1"]["inputs"]["seed"] = random.randint(1, 2**64)
        pixelsource_1 = pixelsource.sample(seed=node_1_seed)
        saveimage_2 = saveimage.save_images(images=get_value_at_index(pixelsource_1, 0), filename_prefix="test", prompt=prompt, extra_pnginfo=extra_pnginfo)
"""


class OfflineReexportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.legacy = self.root / "legacy.py"
        self.legacy.write_text(LEGACY)

    def test_roundtrip(self):
        source = reexport(self.legacy)
        path = self.root / "new.py"
        path.write_text(source)
        record = read_recipe(path)
        original = read_recipe(self.legacy)
        self.assertEqual(record["api_prompt"], original["api_prompt"])
        self.assertEqual(record["frontend_workflow"], original["frontend_workflow"])
        self.assertEqual(record["manifest"]["queue_size"], 1)
        self.assertIn("node_1_seed = resolve_seed(", source)
        self.assertIn("save_receipt_outputs(", source)
        self.assertIn('NODE_CLASS_MAPPINGS["SaveImage"]()', source)
        compile(source, str(path), "exec")

    def test_mismatch_and_missing_call(self):
        for changed in (
            LEGACY.replace(
                'filename_prefix="test", prompt=', 'filename_prefix="wrong", prompt='
            ),
            LEGACY.replace("pixelsource_1, 0)", "pixelsource_1, 1)"),
            LEGACY.replace("random.randint(1, 2**64)", "dangerous()"),
            LEGACY.replace("saveimage_2 =", "wrong_variable ="),
        ):
            with self.subTest(changed=changed):
                self.legacy.write_text(changed)
                with self.assertRaises(ValueError):
                    reexport(self.legacy)

    def test_no_execution_of_legacy_source(self):
        self.legacy.write_text('raise RuntimeError("never execute")\n' + LEGACY)
        self.assertIn("SUPERFLUID_MANIFEST", reexport(self.legacy))
