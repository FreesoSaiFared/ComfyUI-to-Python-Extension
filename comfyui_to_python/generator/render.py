import inspect
import hashlib
import json
import uuid
from pprint import pformat
from typing import Any

import black

from ..node_runtime import import_custom_nodes
from .generated_helpers import (
    add_comfyui_directory_to_sys_path,
    add_extra_model_paths,
    bootstrap_comfyui_runtime,
    cleanup_comfyui_runtime,
    find_path,
    get_comfyui_path,
    get_value_at_index,
)
from .model import GenerationPlan
from .seed_policy import resolve_seed
from .parameter_patch import apply_parameter_patch, canonical_digest
from .managed_inputs import managed_hash, prepare_managed_inputs, verify_managed_inputs
from .output_receipt import output_context, save_receipt_outputs, finish_output_receipt
from .control_capture import (
    control_file_identity,
    capture_control_plan,
    snapshot_controls,
    finish_control_capture,
)


class WorkflowRenderer:
    """Render a generation plan into the final standalone Python source."""

    def render(self, plan: GenerationPlan) -> str:
        recipe = {
            "api_prompt": plan.workflow_data,
            "frontend_workflow": plan.metadata_workflow_data,
            "queue_size": plan.queue_size,
        }
        recipe_hash = hashlib.sha256(
            json.dumps(
                recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        manifest = {
            "schema": "superfluid.recipe.v1",
            "script_id": str(uuid.uuid4()),
            "recipe_sha256": recipe_hash,
            "queue_size": plan.queue_size,
            "has_frontend_workflow": plan.metadata_workflow_data is not None,
            "patchable_inputs": plan.patchable_inputs,
        }
        workflow_literal = self.format_python_literal(plan.workflow_data)
        if plan.metadata_workflow_data is None:
            extra_pnginfo_literal = "None"
        else:
            extra_pnginfo_literal = self.format_python_literal(
                {"workflow": plan.metadata_workflow_data}
            )

        func_strings = []
        for func in [
            get_value_at_index,
            resolve_seed,
            canonical_digest,
            apply_parameter_patch,
            output_context,
            managed_hash,
            prepare_managed_inputs,
            verify_managed_inputs,
            save_receipt_outputs,
            finish_output_receipt,
            control_file_identity,
            capture_control_plan,
            snapshot_controls,
            finish_control_capture,
            get_comfyui_path,
            find_path,
            add_comfyui_directory_to_sys_path,
            add_extra_model_paths,
            bootstrap_comfyui_runtime,
            cleanup_comfyui_runtime,
        ]:
            func_strings.append(f"\n{inspect.getsource(func)}")

        static_imports = [
            "# Imports",
            "import json",
            "import copy",
            "import hashlib",
            "import math",
            "import inspect",
            "import platform",
            "import stat",
            "import re",
            "import tempfile",
            "from pathlib import Path",
            "import os",
            "import random",
            "import sys",
            "import uuid",
            "from typing import Sequence, Mapping, Any, Union",
        ] + func_strings

        if plan.custom_nodes:
            static_imports.append(f"\n{inspect.getsource(import_custom_nodes)}\n")
            custom_nodes_call = "import_custom_nodes()"
        else:
            custom_nodes_call = None

        imports_code = []
        for module_name in sorted(plan.import_statements.keys()):
            class_names = ", ".join(sorted(plan.import_statements[module_name]))
            imports_code.append(f"from {module_name} import {class_names}")

        workflow_section = [
            "# Workflow data",
            f"SUPERFLUID_MANIFEST = {self.format_python_literal(manifest)}",
            "",
            "def build_workflow() -> dict[str, Any]:",
            f"    return {workflow_literal}",
            "",
            "def build_extra_pnginfo() -> dict[str, Any] | None:",
            f"    return {extra_pnginfo_literal}",
            "",
            "workflow = build_workflow()",
            "prompt = json.loads(json.dumps(workflow))",
            "extra_pnginfo = build_extra_pnginfo()",
            "if extra_pnginfo is None:",
            "    extra_pnginfo = {}",
            'extra_pnginfo["superfluid"] = dict(SUPERFLUID_MANIFEST)',
        ]

        execution_section = [
            "# Workflow execution",
            "def main(unload_models: bool | None = None):",
            '    seed_mode = os.environ.get("SUPERFLUID_SEED_MODE", "fixed")',
            '    if seed_mode not in ("fixed", "random"):',
            '        raise ValueError("SUPERFLUID_SEED_MODE must be fixed or random")',
            '    patch_path = os.environ.get("SUPERFLUID_PATCH_FILE")',
            "    patch = None",
            "    if patch_path:",
            '        with open(patch_path, encoding="utf-8") as file:',
            "            patch = json.load(file)",
            '    if patch is not None and seed_mode != "fixed":',
            '        raise ValueError("Controlled patches require fixed seed mode")',
            '    recipe = {"api_prompt": build_workflow(), "frontend_workflow": (build_extra_pnginfo() or {}).get("workflow"), "queue_size": SUPERFLUID_MANIFEST["queue_size"]}',
            '    patched, changes = apply_parameter_patch(recipe, SUPERFLUID_MANIFEST, SUPERFLUID_MANIFEST["patchable_inputs"], patch)',
            '    receipt_context = output_context(SUPERFLUID_MANIFEST["queue_size"])',
            "    patched, input_bindings = prepare_managed_inputs(patched, SUPERFLUID_MANIFEST, receipt_context, seed_mode, patch, globals().get('__file__'))",
            "    output_receipts = []",
            "    bootstrap_comfyui_runtime()",
            "    add_extra_model_paths()",
            "    prompt.clear()",
            "    prompt.update(patched)",
            "    extra_pnginfo.clear()",
            "    extra_pnginfo.update(build_extra_pnginfo() or {})",
            '    extra_pnginfo["superfluid"] = dict(SUPERFLUID_MANIFEST)',
            '    extra_pnginfo["superfluid"]["execution_id"] = str(uuid.uuid4())',
            '    extra_pnginfo["superfluid"]["iteration"] = -1',
            '    if receipt_context["managed"]:',
            '        extra_pnginfo["superfluid"]["job_id"] = receipt_context["job_id"]',
            '    extra_pnginfo["superfluid"]["seed_mode"] = seed_mode',
            '    extra_pnginfo["superfluid"]["realized_seeds"] = {}',
            '    extra_pnginfo["superfluid"]["parameter_changes"] = changes',
            '    extra_pnginfo["superfluid"]["effective_prompt_sha256"] = canonical_digest(patched)',
            '    extra_pnginfo["superfluid"]["input_bindings"] = input_bindings',
            "    if changes or input_bindings:",
            '        extra_pnginfo.pop("workflow", None)',
        ]
        if custom_nodes_call:
            execution_section.append(f"    {custom_nodes_call}")
        if imports_code:
            execution_section.extend(["", "    # Node imports"])
            execution_section.extend(f"    {line}" for line in imports_code)
        execution_section.extend(
            [
                "",
                "    import torch",
                '    control_capture = os.environ.get("SUPERFLUID_CAPTURE_CONTROLS", "0")',
                '    if control_capture not in ("0", "1"):',
                '        raise ValueError("SUPERFLUID_CAPTURE_CONTROLS must be 0 or 1")',
                "    control_before = None",
                "    previous_input_dir = None",
                "    try:",
                "        if input_bindings:",
                "            import folder_paths",
                "            previous_input_dir = folder_paths.get_input_directory()",
                '            folder_paths.set_input_directory(receipt_context["input_root"])',
                '        if control_capture == "1":',
                "            import folder_paths",
                "            from nodes import NODE_CLASS_MAPPINGS as control_node_mappings",
                "            control_before = snapshot_controls(capture_control_plan(prompt, control_node_mappings, folder_paths, torch))",
                "        with torch.inference_mode():",
            ]
        )
        execution_section.extend(
            self.build_function_body(
                plan.special_functions_code, "pass", indentation="            "
            ).splitlines()
        )
        execution_section.append(f"            for q in range({plan.queue_size}):")
        execution_section.append(
            '                extra_pnginfo["superfluid"]["iteration"] = q'
        )
        execution_section.extend(
            self.build_function_body(
                plan.loop_code, "pass", indentation="                "
            ).splitlines()
        )
        execution_section.extend(
            [
                "        if control_before is not None:",
                "            control_after = snapshot_controls(capture_control_plan(prompt, control_node_mappings, folder_paths, torch))",
                "            controls = finish_control_capture(control_before, control_after)",
                '            extra_pnginfo["superfluid"]["control_evidence"] = controls',
                "            for receipt in output_receipts:",
                '                receipt["provenance"]["control_evidence"] = controls',
                "        verify_managed_inputs(receipt_context, input_bindings)",
                "        finish_output_receipt(output_receipts, receipt_context, extra_pnginfo)",
                "    finally:",
                "        if previous_input_dir is not None:",
                "            folder_paths.set_input_directory(previous_input_dir)",
                "        cleanup_comfyui_runtime(unload_models=unload_models)",
            ]
        )

        entrypoint_section = [
            "# Entrypoint",
            'if __name__ == "__main__":',
            '    if len(sys.argv) == 2 and sys.argv[1] == "--superfluid-describe":',
            "        print(json.dumps(SUPERFLUID_MANIFEST, indent=2))",
            '    elif len(sys.argv) == 2 and sys.argv[1] == "--superfluid-export-api":',
            "        print(json.dumps(build_workflow(), indent=2, ensure_ascii=False))",
            '    elif len(sys.argv) == 2 and sys.argv[1] == "--superfluid-export-comfy":',
            "        metadata = build_extra_pnginfo()",
            '        if metadata is None or "workflow" not in metadata:',
            '            raise SystemExit("Frontend workflow unavailable; use --superfluid-export-api")',
            '        print(json.dumps(metadata["workflow"], indent=2, ensure_ascii=False))',
            "    else:",
            "        main()",
        ]

        final_code = "\n".join(
            static_imports
            + [""]
            + workflow_section
            + [""]
            + execution_section
            + [""]
            + entrypoint_section
        )
        return black.format_str(final_code, mode=black.Mode())

    @staticmethod
    def format_python_literal(value: Any) -> str:
        return pformat(value, sort_dicts=False)

    @staticmethod
    def build_function_body(
        code_lines: list[str], empty_fallback: str, indentation: str = "    "
    ) -> str:
        if not code_lines:
            return f"{indentation}{empty_fallback}"
        formatted_lines = []
        for line in code_lines:
            stripped_line = line.lstrip()
            if not stripped_line.endswith("\n"):
                stripped_line += "\n"
            formatted_lines.append(f"{indentation}{stripped_line}")
        return "".join(formatted_lines).rstrip()
