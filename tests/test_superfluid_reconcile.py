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
from comfyui_to_python.experiments.ingest import direct_png, record_evidence
from comfyui_to_python.experiments.lineage import Lineage
from comfyui_to_python.experiments.reconcile import reconcile
from comfyui_to_python.experiments.recommend import recommend
from test_superfluid_output import PixelSource, SaveImage


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Lineage(self.root / "lineage.sqlite")
        self.addCleanup(self.store.close)
        self.graph = {
            "1": {"class_type": "PixelSource", "inputs": {"seed": 7}},
            "2": {
                "class_type": "SaveImage",
                "inputs": {"images": ["1", 0], "filename_prefix": "original"},
            },
        }
        code = StringIO()
        mappings = {"PixelSource": PixelSource, "SaveImage": SaveImage}
        ComfyUItoPython(
            workflow=json.dumps(self.graph),
            output_file=code,
            queue_size=1,
            node_class_mappings=mappings,
        )
        self.script = self.root / "entry.py"
        self.script.write_text(code.getvalue())
        self.ns = {"__name__": "fixture", "__file__": str(self.script)}
        exec(compile(code.getvalue(), str(self.script), "exec"), self.ns)
        for hook in (
            "bootstrap_comfyui_runtime",
            "add_extra_model_paths",
            "cleanup_comfyui_runtime",
        ):
            self.ns[hook] = lambda *a, **k: None
        self.fake = {
            "nodes": SimpleNamespace(NODE_CLASS_MAPPINGS=mappings),
            "folder_paths": SimpleNamespace(),
            "torch": SimpleNamespace(inference_mode=nullcontext),
        }

    def generate(self, name, changes=None):
        out = self.root / name
        out.mkdir()
        result = out / "receipt.json"
        patch_path = ""
        if changes:
            p = out / "patch.json"
            p.write_text(
                json.dumps(
                    {
                        "schema": "superfluid.patch.v1",
                        "base_recipe_sha256": self.ns["SUPERFLUID_MANIFEST"][
                            "recipe_sha256"
                        ],
                        "changes": changes,
                    }
                )
            )
            patch_path = str(p)
        with (
            patch.object(SaveImage, "output_dir", str(out)),
            patch.dict(sys.modules, self.fake),
            patch.dict(
                os.environ,
                {
                    "SUPERFLUID_RESULT_FILE": str(result),
                    "SUPERFLUID_CAPTURE_CONTROLS": "1",
                    "SUPERFLUID_SEED_MODE": "fixed",
                    "SUPERFLUID_PATCH_FILE": patch_path,
                },
            ),
        ):
            self.ns["main"]()
        row = json.loads(result.read_text())["outputs"][0]
        image = Path(row["path"])
        key = record_evidence(self.store.db, direct_png(image))
        return key, image, result

    def admit(self, entry):
        return reconcile(self.store, *entry, self.script, node_id="2")

    def test_receipt_to_recommendation(self):
        first = self.generate("a")
        a = self.admit(first)
        self.assertEqual(self.admit(first), a)
        changes = [
            {"node": "1", "input": "seed", "before": 7, "after": 8},
            {
                "node": "2",
                "input": "filename_prefix",
                "before": "original",
                "after": "variant",
            },
        ]
        b = self.admit(self.generate("b", changes))
        self.assertEqual(a["configuration"]["controls"], b["configuration"]["controls"])
        self.assertEqual(
            a["observation"]["verification"],
            "receipt_and_png_consistent_partial_control_coverage",
        )
        self.assertEqual(
            len(
                recommend(
                    self.store, a["configuration"]["id"], b["configuration"]["id"]
                )["candidates"]
            ),
            2,
        )
        self.assertEqual(
            self.store.db.execute("SELECT count(*) FROM reconciled_outputs").fetchone()[
                0
            ],
            2,
        )

    def test_reject_tampered_receipt(self):
        key, image, result = self.generate("a")
        doc = json.loads(result.read_text())
        bad = copy.deepcopy(doc)
        bad["outputs"][0]["provenance"]["control_evidence"]["runtime_ref"] = (
            "art:" + "0" * 64
        )
        result.write_text(json.dumps(bad))
        with self.assertRaisesRegex(ValueError, "Control receipt inconsistent"):
            self.admit((key, image, result))
        self.assertEqual(
            self.store.db.execute("SELECT count(*) FROM observations").fetchone()[0], 0
        )
        result.write_text(json.dumps(doc))
        self.admit((key, image, result))
        bad = copy.deepcopy(doc)
        bad["outputs"][0]["provenance"]["control_evidence"]["snapshot"]["gaps"].append(
            {"reason": "different claim"}
        )
        from comfyui_to_python.generator.control_capture import finish_control_capture

        snapshot = bad["outputs"][0]["provenance"]["control_evidence"]["snapshot"]
        bad["outputs"][0]["provenance"]["control_evidence"] = finish_control_capture(
            snapshot, snapshot
        )
        result.write_text(json.dumps(bad))
        with self.assertRaisesRegex(ValueError, "Conflicting execution coordinate"):
            self.admit((key, image, result))

    def test_historical_without_matching_metadata(self):
        from PIL import Image

        image = self.root / "legacy.png"
        Image.new("RGB", (4, 4)).save(image)
        key = record_evidence(self.store.db, direct_png(image))
        _, _, result = self.generate("a")
        with self.assertRaisesRegex(ValueError, "Receipt output mismatch"):
            self.admit((key, image, result))

    def test_materialized_chain_to_recommendation(self):
        from tools.materialize_variation import materialize

        first = self.admit(self.generate("base-output"))
        base = self.script
        target = copy.deepcopy(self.graph)
        target["1"]["inputs"]["seed"] = 8
        target["2"]["inputs"]["filename_prefix"] = "variant"
        child = self.root / "child.py"
        child.write_bytes(materialize(base, target)[0])
        self.script = child
        self.ns = {"__name__": "fixture", "__file__": str(child)}
        exec(compile(child.read_bytes(), str(child), "exec"), self.ns)
        for hook in (
            "bootstrap_comfyui_runtime",
            "add_extra_model_paths",
            "cleanup_comfyui_runtime",
        ):
            self.ns[hook] = lambda *a, **k: None
        entry = self.generate("child-output")
        second = reconcile(self.store, *entry, child, node_id="2", parents=[base])
        self.assertEqual(len(second["reconciliation"]["verified_script_chain"]), 2)
        self.assertEqual(
            first["configuration"]["recipe_sha256"],
            second["configuration"]["recipe_sha256"],
        )
        self.assertEqual(
            len(
                recommend(
                    self.store,
                    first["configuration"]["id"],
                    second["configuration"]["id"],
                )["candidates"]
            ),
            2,
        )
