import inspect
import json
import keyword
import random
import re
from typing import Any, Callable

from .model import GenerationPlan


class WorkflowPlanner:
    """Convert ordered workflow nodes into a renderer-ready generation plan."""

    def __init__(self, node_class_mappings: dict, base_node_class_mappings: dict):
        self.node_class_mappings = node_class_mappings
        self.base_node_class_mappings = base_node_class_mappings

    @staticmethod
    def sanitize_node_id(node_id: str) -> str:
        sanitized = re.sub(r"[^a-z0-9_]", "_", str(node_id).lower().strip())
        sanitized = re.sub(r"_+", "_", sanitized).strip("_")
        if not sanitized:
            sanitized = "node"
        return sanitized

    @staticmethod
    def clean_variable_name(class_type: str) -> str:
        clean_name = class_type.lower().strip().replace("-", "_").replace(" ", "_")
        clean_name = re.sub(r"[^a-z0-9_]", "", clean_name)
        if clean_name[0].isdigit():
            clean_name = "_" + clean_name
        return clean_name

    def build_plan(
        self,
        load_order: list[tuple[str, dict, bool]],
        workflow_data: dict,
        metadata_workflow_data: dict | None = None,
        queue_size: int = 10,
    ) -> GenerationPlan:
        import_statements = {"nodes": {"NODE_CLASS_MAPPINGS"}}
        executed_variables = {}
        special_functions_code = []
        code = []
        initialized_objects = {}
        custom_nodes = False
        patchable_inputs = {}

        for idx, data, is_special_function in load_order:
            inputs, class_type = data["inputs"], data["class_type"]
            input_types = self.node_class_mappings[class_type].INPUT_TYPES()
            input_value_types = self.get_input_value_types(input_types)
            class_def = self.node_class_mappings[class_type]()

            missing_required_variable = False
            if "required" in input_types.keys():
                for required in input_types["required"]:
                    if required not in inputs.keys():
                        missing_required_variable = True
            if missing_required_variable:
                continue

            if class_type not in initialized_objects:
                if class_type == "PreviewImage":
                    continue

                class_type, import_statement, class_code = self.get_class_info(
                    class_type
                )
                initialized_objects[class_type] = self.clean_variable_name(class_type)
                if class_type in self.base_node_class_mappings.keys():
                    module_name, import_name = import_statement
                    import_statements.setdefault(module_name, set()).add(import_name)
                if 'NODE_CLASS_MAPPINGS["' in class_code:
                    custom_nodes = True
                special_functions_code.append(class_code)

            class_def_params = self.get_function_parameters(
                getattr(class_def, class_def.FUNCTION)
            )
            no_params = class_def_params is None

            inputs = {
                key: value
                for key, value in inputs.items()
                if no_params or key in class_def_params
            }

            hidden_inputs = input_types.get("hidden", {})
            if "unique_id" in hidden_inputs and (
                no_params or "unique_id" in class_def_params
            ):
                inputs["unique_id"] = random.randint(1, 2**64)
            if "prompt" in hidden_inputs and (
                no_params or "prompt" in class_def_params
            ):
                inputs["prompt"] = {"variable_name": "prompt"}
            if "extra_pnginfo" in hidden_inputs and (
                no_params or "extra_pnginfo" in class_def_params
            ):
                inputs["extra_pnginfo"] = {"variable_name": "extra_pnginfo"}
            if "hidden" not in input_types and class_def_params is not None:
                if "unique_id" in class_def_params:
                    inputs["unique_id"] = random.randint(1, 2**64)

            executed_variables[idx] = (
                f"{self.clean_variable_name(class_type)}_"
                f"{self.sanitize_node_id(str(idx))}"
            )
            inputs = self.update_inputs(inputs, executed_variables)
            seed_sync_code = self.create_prompt_seed_sync_code(
                idx, inputs, input_value_types, is_special_function
            )

            # Literal scalar arguments are looked up at runtime, never compiled
            # into calls independently of the patched API prompt.
            for key, value in list(inputs.items()):
                original = data["inputs"].get(key)
                if (
                    key not in hidden_inputs
                    and key in data["inputs"]
                    and type(original) in (str, int, float, bool)
                ):
                    patchable_inputs.setdefault(str(idx), []).append(key)
                    if key not in ("seed", "noise_seed"):
                        inputs[key] = {
                            "variable_name": f'prompt[{str(idx)!r}]["inputs"][{key!r}]'
                        }

            target_lines = special_functions_code if is_special_function else code
            if seed_sync_code:
                target_lines.extend(seed_sync_code)
            if class_type == "SaveImage":
                target_lines.append(
                    f'if receipt_context["managed"]: {initialized_objects[class_type]}.output_dir = receipt_context["root"]'
                )
            target_lines.append(
                self.create_function_call_code(
                    initialized_objects[class_type],
                    class_def.FUNCTION,
                    executed_variables[idx],
                    is_special_function,
                    input_value_types=input_value_types,
                    **inputs,
                )
            )
            if class_type == "SaveImage":
                target_lines.append(
                    f"save_receipt_outputs({str(idx)!r}, {executed_variables[idx]}, "
                    f"{initialized_objects[class_type]}.output_dir, prompt, extra_pnginfo, output_receipts, receipt_context)"
                )

        return GenerationPlan(
            import_statements=import_statements,
            special_functions_code=special_functions_code,
            loop_code=code,
            workflow_data=workflow_data,
            metadata_workflow_data=metadata_workflow_data,
            queue_size=queue_size,
            custom_nodes=custom_nodes,
            patchable_inputs=patchable_inputs,
        )

    def create_function_call_code(
        self,
        obj_name: str,
        func: str,
        variable_name: str,
        is_special_function: bool,
        input_value_types: dict[str, str] | None = None,
        **kwargs,
    ) -> str:
        args = ", ".join(
            self.format_arg(key, value, (input_value_types or {}).get(key))
            for key, value in kwargs.items()
        )
        code = f"{variable_name} = {obj_name}.{func}({args})\n"
        if not is_special_function:
            code = f"\t{code}"
        return code

    def create_prompt_seed_sync_code(
        self,
        node_id: str,
        inputs: dict,
        input_value_types: dict[str, str],
        is_special_function: bool,
    ) -> list[str]:
        seed_sync_lines = []
        for key in ("seed", "noise_seed"):
            if key not in inputs:
                continue
            seed_variable = f"node_{self.sanitize_node_id(str(node_id))}_{self.clean_variable_name(key)}"
            value = inputs[key]
            linked = isinstance(value, dict) and "variable_name" in value
            value_code = (
                value["variable_name"]
                if linked
                else f'prompt[{str(node_id)!r}]["inputs"][{key!r}]'
            )
            as_string = input_value_types.get(key) == "STRING"
            randomize = "False" if linked else 'seed_mode == "random"'
            seed_sync_lines.append(
                f"{seed_variable} = resolve_seed({value_code}, "
                f"as_string={as_string}, randomize={randomize})"
            )
            if not linked:
                seed_sync_lines.append(
                    f'prompt[{str(node_id)!r}]["inputs"][{key!r}] = {seed_variable}'
                )
            seed_sync_lines.append(
                f'extra_pnginfo["superfluid"]["realized_seeds"].setdefault('
                f"{str(node_id)!r}, {{}})[{key!r}] = str({seed_variable})"
            )
            inputs[key] = {"variable_name": seed_variable}

        if not seed_sync_lines:
            return []

        indentation = "" if is_special_function else "\t"
        return [f"{indentation}{line}\n" for line in seed_sync_lines]

    def format_arg(
        self, key: str, value: Any, input_value_type: str | None = None
    ) -> str:
        value_code = self.format_arg_value(key, value, input_value_type)
        if key.isidentifier() and not keyword.iskeyword(key):
            return f"{key}={value_code}"
        return f"**{{{json.dumps(key)}: {value_code}}}"

    @staticmethod
    def format_arg_value(
        key: str, value: Any, input_value_type: str | None = None
    ) -> str:
        if isinstance(value, dict) and "variable_name" in value:
            return value["variable_name"]
        if isinstance(value, str):
            return json.dumps(value)
        return repr(value)

    @staticmethod
    def get_input_value_types(input_types: dict) -> dict[str, str]:
        value_types = {}
        for section in ("required", "optional", "hidden"):
            for key, value in input_types.get(section, {}).items():
                if isinstance(value, tuple) and value:
                    value_types[key] = value[0]
                elif isinstance(value, str):
                    value_types[key] = value
        return value_types

    def get_class_info(self, class_type: str) -> tuple[str, tuple[str, str], str]:
        class_obj = self.base_node_class_mappings.get(class_type)
        module_name = "nodes"
        if class_obj is not None:
            module_name = class_obj.__module__
        variable_name = self.clean_variable_name(class_type)
        is_importable_module = bool(
            module_name
            and "/" not in module_name
            and "\\" not in module_name
            and all(part.isidentifier() for part in module_name.split("."))
        )
        if class_type in self.base_node_class_mappings.keys() and is_importable_module:
            import_statement = (module_name, class_type)
            class_code = f"{variable_name} = {class_type.strip()}()"
        else:
            import_statement = ("nodes", "NODE_CLASS_MAPPINGS")
            class_code = f'{variable_name} = NODE_CLASS_MAPPINGS["{class_type}"]()'
        return class_type, import_statement, class_code

    @staticmethod
    def get_function_parameters(func: Callable) -> list | None:
        signature = inspect.signature(func)
        parameters = {
            name: param.default if param.default != param.empty else None
            for name, param in signature.parameters.items()
        }
        catch_all = any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in signature.parameters.values()
        )
        return list(parameters.keys()) if not catch_all else None

    def update_inputs(self, inputs: dict, executed_variables: dict) -> dict:
        for key in inputs.keys():
            if (
                isinstance(inputs[key], list)
                and inputs[key][0] in executed_variables.keys()
            ):
                inputs[key] = {
                    "variable_name": f"get_value_at_index({executed_variables[inputs[key][0]]}, {inputs[key][1]})"
                }
        return inputs
