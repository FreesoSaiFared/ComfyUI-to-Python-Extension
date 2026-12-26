"""Exercise installed renderd Store/LocalWorker/supervisor with CPU-only node shims.

No production service calls, real queue mutations, GPU imports or handler registration.
The entire store, runtime shim and worker attempt live in a temporary directory.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import time
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from comfyui_to_python import ComfyUItoPython
from tools.read_recipe import read_recipe

NODES = """
from pathlib import Path
import json
from PIL import Image, PngImagePlugin
import folder_paths

class LoadImage:
    CATEGORY = "image"
    FUNCTION = "load_image"
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"image": ("STRING",)}}
    def load_image(self,image):
        with Image.open(Path(folder_paths.get_input_directory()) / image) as im:
            return ([im.copy()],)

class SaveImage:
    CATEGORY = "image"
    FUNCTION = "save_images"
    output_dir = None
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"images": ("IMAGE",), "filename_prefix": ("STRING",)},
                "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"}}
    def save_images(self,images,filename_prefix,prompt,extra_pnginfo):
        rows=[]
        for i,im in enumerate(images):
            name=f"{filename_prefix}-{i}.png"
            meta=PngImagePlugin.PngInfo()
            meta.add_text("prompt",json.dumps(prompt))
            meta.add_text("superfluid",json.dumps(extra_pnginfo["superfluid"]))
            im.save(Path(self.output_dir)/name,pnginfo=meta)
            rows.append({"filename":name,"subfolder":"","type":"output"})
        return {"ui":{"images":rows}}

NODE_CLASS_MAPPINGS={"LoadImage":LoadImage,"SaveImage":SaveImage}
"""


class OfflineComfy:
    def queue(self):
        return {"queue_running": [], "queue_pending": []}


def fixture_runtime(root):
    root.mkdir()
    files = {
        "nodes.py": NODES,
        "folder_paths.py": 'directory = "original"\ndef get_input_directory(): return directory\ndef set_input_directory(path):\n    global directory\n    directory=path\n',
        "torch.py": "from contextlib import nullcontext as inference_mode\n",
        "main.py": "def load_extra_path_config(path): pass\n",
        "cuda_malloc.py": 'def get_torch_version_noimport(): return "fixture"\n',
        "comfy/__init__.py": "",
        "comfy/options.py": "def enable_args_parsing(): pass\n",
        "comfy/cli_args.py": "from types import SimpleNamespace\nargs=SimpleNamespace(default_device=None,cuda_device=None,oneapi_device_selector=None,deterministic=False)\n",
        "comfy/model_management.py": "def cleanup_models_gc(): pass\ndef soft_empty_cache(): pass\n",
    }
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(content)


def run(worker_root):
    sys.path.insert(0, str(worker_root))
    from queue_store import Store, CONTRACTS
    from local_worker import LocalWorker

    with tempfile.TemporaryDirectory(prefix="superfluid-worker-fixture-") as directory:
        root = Path(directory)
        runtime = root / "runtime"
        fixture_runtime(runtime)
        sys.path.insert(0, str(runtime))
        import nodes

        assert Path(nodes.__file__).parent == runtime
        graph = {
            "1": {"class_type": "LoadImage", "inputs": {"image": "old.png"}},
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
            node_class_mappings=nodes.NODE_CLASS_MAPPINGS,
        )
        script = root / "generated.py"
        script.write_text(code.getvalue())
        record = read_recipe(script)
        source = root / "fixture.png"
        Image.new("RGB", (4, 4), (13, 27, 39)).save(source)
        store = Store(root / "isolated-store")
        aid = store.stage_file(source, "image/png")["id"]
        script_id = store.stage_file(script, "text/x-python")["id"]
        e = json.loads((CONTRACTS / "example.job.json").read_text())
        e.update(request_id="exporter_cpu_fixture", priority="interactive")
        e["inputs"].update(
            target_service="svc:python-render",
            promotion=None,
            generation_seed="0",
            selection={"node_id": "2", "batch_index": 0},
            profile={"tier": "draft", "preset_id": "fixture", "patch_ref": None},
            resources={
                "gpu_count": 1,
                "min_vram_mib": 0,
                "min_ram_mib": 0,
                "estimated_seconds": 1,
                "measurement_ref": None,
            },
            input_artifacts=[
                {
                    "name": "reference",
                    "artifact_id": aid,
                    "node_id": "1",
                    "input_name": "image",
                }
            ],
        )
        e["inputs"]["recipe"].update(
            kind="python-entrypoint",
            artifact_id=script_id,
            recipe_sha256=record["manifest"]["recipe_sha256"],
            handler_id="fixture.python",
        )
        worker = LocalWorker(
            store,
            "fixture:cpu",
            ["svc:python-render"],
            OfflineComfy(),
            {
                "fixture.python": {
                    "artifact_id": script_id,
                    "interpreter": sys.executable,
                }
            },
        )
        cap = {"gpu_count": 1, "free_vram_mib": 1000, "free_ram_mib": 1000}

        def execute(request):
            before = set(worker.journal.iterdir())
            j = store.enqueue(request)["job_id"]
            worker.tick(True, cap)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                status = store.status(j)
                if status["status"] in ("completed", "failed"):
                    break
                time.sleep(0.1)
                worker.tick(True, cap)
            created = set(worker.journal.iterdir()) - before
            assert len(created) == 1, (status, created)
            d = created.pop()
            assert status["status"] in ("completed", "failed"), status
            terminal = json.loads((d / "terminal.json").read_text())
            return status, d, terminal

        with patch.dict(
            os.environ,
            {
                "COMFYUI_PATH": str(runtime),
                "SUPERFLUID_SEED_MODE": "fixed",
                "SUPERFLUID_PATCH_FILE": "",
                "SUPERFLUID_CAPTURE_CONTROLS": "0",
            },
        ):
            status, d, terminal = execute(e)
            if status["status"] != "completed":
                raise AssertionError((status, (d / "stderr.log").read_text()))
            assert terminal["exit_code"] == 0 and not terminal["error"]
            manifest = json.loads(
                store.artifact_path(status["result_manifest_ref"]).read_text()
            )
            result = json.loads((d / "result.json").read_text())
            out = manifest["outputs"][0]
            assert out["role"] == "selected" and out["seed"] is None
            assert out["artifact_id"] == result["outputs"][0]["artifact_id"]
            data = store.artifact_path(out["artifact_id"])
            assert (
                "art:" + hashlib.sha256(data.read_bytes()).hexdigest()
                == out["artifact_id"]
            )
            with Image.open(data) as im:
                assert im.getpixel((0, 0)) == (13, 27, 39)
                assert (
                    json.loads(im.info["prompt"])["1"]["inputs"]["image"] == "reference"
                )
            assert (
                result["outputs"][0]["provenance"]["input_bindings"][0]["artifact_id"]
                == aid
            )
            events = store.events(status["job_id"], 0)
            assert events[-1]["state"] == "completed"
            # Changed seed must fail inside the actual child before model bootstrap.
            e["request_id"] = "exporter_cpu_bad_seed"
            e["inputs"]["generation_seed"] = "1"
            bad, bd, bt = execute(e)
            assert bad["status"] == "failed" and bt["exit_code"] != 0
            assert "Missing supported base seed" in (bd / "stderr.log").read_text()
            assert not (bd / "result.json").exists()
            return {
                "scope": "isolated actual worker and supervisor; CPU node/runtime shims",
                "script_artifact": script_id,
                "input_artifact": aid,
                "job_id": status["job_id"],
                "result_manifest_ref": status["result_manifest_ref"],
                "result_manifest": manifest,
                "result_receipt": result,
                "terminal": terminal,
                "events": events,
                "negative": {
                    "job_id": bad["job_id"],
                    "status": bad["status"],
                    "terminal": bt,
                },
                "production_mutations": False,
                "actual_comfy_runtime": False,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker-root", required=True, type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    receipt = run(args.worker_root)
    with args.receipt.open("x") as f:
        json.dump(receipt, f, indent=2)
    print(
        json.dumps(
            {k: v for k, v in receipt.items() if k not in ("result_receipt", "events")},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
