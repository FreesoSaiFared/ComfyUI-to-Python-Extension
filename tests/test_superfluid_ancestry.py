import copy
import tempfile
import unittest
from io import StringIO
from pathlib import Path
import json

from comfyui_to_python import ComfyUItoPython
from comfyui_to_python.experiments.ancestry import verify_ancestry, load_source
from test_superfluid_output import PixelSource, SaveImage
from tools.materialize_variation import materialize


class AncestryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.graph = {
            "1": {"class_type": "PixelSource", "inputs": {"seed": 7}},
            "2": {
                "class_type": "SaveImage",
                "inputs": {"images": ["1", 0], "filename_prefix": "a"},
            },
        }
        code = StringIO()
        ComfyUItoPython(
            workflow=json.dumps(self.graph),
            output_file=code,
            queue_size=1,
            node_class_mappings={"PixelSource": PixelSource, "SaveImage": SaveImage},
        )
        self.base = self.root / "base.py"
        self.base.write_text(code.getvalue())
        graph = copy.deepcopy(self.graph)
        graph["1"]["inputs"]["seed"] = 8
        self.child = self.root / "child.py"
        self.child.write_bytes(materialize(self.base, graph)[0])
        graph["2"]["inputs"]["filename_prefix"] = "b"
        self.grandchild = self.root / "grandchild.py"
        self.grandchild.write_bytes(materialize(self.child, graph)[0])

    def test_complete_chain(self):
        raw, rec = load_source(self.grandchild)
        chain = verify_ancestry(raw, rec, [self.base, self.child])
        self.assertEqual(len(chain), 3)
        self.assertEqual(
            chain[-1]["recipe_sha256"],
            load_source(self.base)[1]["manifest"]["recipe_sha256"],
        )
        self.assertEqual(len(verify_ancestry(raw, rec)), 1)

    def test_missing_and_unused(self):
        raw, rec = load_source(self.grandchild)
        with self.assertRaisesRegex(ValueError, "Missing or cyclic"):
            verify_ancestry(raw, rec, [self.child])
        raw, rec = load_source(self.child)
        with self.assertRaisesRegex(ValueError, "Unused"):
            verify_ancestry(raw, rec, [self.base, self.grandchild])

    def test_nonrecipe_mutation(self):
        raw, rec = load_source(self.child)
        with self.assertRaisesRegex(ValueError, "Nonrecipe parent code differs"):
            verify_ancestry(raw + b"\nraise RuntimeError('tamper')\n", rec, [self.base])
