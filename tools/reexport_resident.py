"""Re-render a narrowly supported resident export without importing ComfyUI.

The resident script is parsed, never executed. Its call structure is checked
against the exact API graph; unsupported shapes fail closed.
"""

import argparse
import ast
import hashlib
import json
from pathlib import Path

from comfyui_to_python.generator.planner import WorkflowPlanner
from comfyui_to_python.generator.render import WorkflowRenderer
from tools.read_recipe import read_recipe


def is_name(node, name):
    return isinstance(node, ast.Name) and node.id == name


def constructor_type(call):
    if not isinstance(call, ast.Call) or call.args or call.keywords:
        return None
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Subscript) and is_name(
        call.func.value, "NODE_CLASS_MAPPINGS"
    ):
        return ast.literal_eval(call.func.slice)
    return None


def make_proxy(cls, method, hidden, inputs):
    # These are data-only proxies, not actual ComfyUI node implementations.
    def invoke(self, **kwargs):
        raise AssertionError("Offline export must not execute a node")

    def input_types(_):
        return {
            "required": {
                k: ("STRING" if isinstance(v, str) else "INT",)
                for k, v in inputs.items()
            },
            "hidden": {
                k: {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"}[k]
                for k in hidden
            },
        }

    return type(
        cls,
        (),
        {
            "__module__": "offline/schema",
            "CATEGORY": "offline",
            "FUNCTION": method,
            "INPUT_TYPES": classmethod(input_types),
            method: invoke,
        },
    )


def reexport(path):
    data = read_recipe(path)
    if data["manifest"] is not None:
        raise ValueError("Expected legacy resident export")
    graph = data["api_prompt"]
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    main = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"
    )
    loops = [n for n in ast.walk(main) if isinstance(n, ast.For)]
    if (
        len(loops) != 1
        or not is_name(loops[0].target, "q")
        or not isinstance(loops[0].iter, ast.Call)
        or not is_name(loops[0].iter.func, "range")
        or len(loops[0].iter.args) != 1
        or loops[0].iter.keywords
    ):
        raise ValueError("Unsupported execution loop")
    queue = ast.literal_eval(loops[0].iter.args[0])
    if type(queue) is not int or not 1 <= queue <= 256:
        raise ValueError("Unsupported queue size")
    in_loop = {id(n) for n in ast.walk(loops[0])}
    assignments = sorted(
        (n for n in ast.walk(main) if isinstance(n, ast.Assign)), key=lambda n: n.lineno
    )
    constructors = {}
    seen = {}
    schemas = {}
    order = []
    variables = {}
    for node, entry in graph.items():
        name = (
            WorkflowPlanner.clean_variable_name(entry["class_type"])
            + "_"
            + WorkflowPlanner.sanitize_node_id(node)
        )
        if name in variables:
            raise ValueError("Ambiguous generated variable")
        variables[name] = node
    for stmt in assignments:
        if (
            len(stmt.targets) != 1
            or not isinstance(stmt.targets[0], ast.Name)
            or not isinstance(stmt.value, ast.Call)
        ):
            continue
        target = stmt.targets[0].id
        call = stmt.value
        cls = constructor_type(call)
        if cls in {entry["class_type"] for entry in graph.values()}:
            constructors[target] = cls
            continue
        if target not in variables:
            continue
        node = variables[target]
        entry = graph[node]
        if (
            node in seen
            or not isinstance(call.func, ast.Attribute)
            or not isinstance(call.func.value, ast.Name)
            or constructors.get(call.func.value.id) != entry["class_type"]
            or call.args
        ):
            raise ValueError(f"Unmatched node call: {node}")
        if any(k.arg is None for k in call.keywords):
            raise ValueError("Unsupported expanded arguments")
        actual = {k.arg: k.value for k in call.keywords}
        inputs = entry["inputs"]
        hidden = set(actual) - set(inputs)
        if not hidden <= {"prompt", "extra_pnginfo"} or set(inputs) - set(actual):
            raise ValueError(f"Argument coverage mismatch: {node}")
        for key in hidden:
            if not is_name(actual[key], key):
                raise ValueError("Hidden argument mismatch")
        for key, value in inputs.items():
            arg = actual[key]
            if isinstance(value, list):
                if (
                    len(value) != 2
                    or value[0] not in graph
                    or value[0] not in seen
                    or not isinstance(arg, ast.Call)
                    or not is_name(arg.func, "get_value_at_index")
                    or len(arg.args) != 2
                    or arg.keywords
                    or not is_name(arg.args[0], seen[value[0]])
                    or ast.literal_eval(arg.args[1]) != value[1]
                ):
                    raise ValueError(f"Link mismatch: {node}:{key}")
            elif key in ("seed", "noise_seed") and isinstance(arg, ast.Name):
                # The old exporter used a synthesized random seed variable.
                # Accept only its exact expected shape, then use graph literal.
                expected = f"node_{WorkflowPlanner.sanitize_node_id(node)}_{key}"
                if arg.id != expected or type(value) not in (int, str):
                    raise ValueError("Unsupported seed expression")
                prior = [
                    s
                    for s in assignments
                    if s.lineno < stmt.lineno
                    and any(is_name(t, expected) for t in s.targets)
                ]
                if len(prior) != 1 or not isinstance(prior[0].value, ast.Call):
                    raise ValueError("Missing legacy seed assignment")
                expr = prior[0].value
                if (
                    isinstance(expr.func, ast.Name)
                    and expr.func.id == "str"
                    and len(expr.args) == 1
                ):
                    expr = expr.args[0]
                if (
                    not isinstance(expr, ast.Call)
                    or not isinstance(expr.func, ast.Attribute)
                    or not is_name(expr.func.value, "random")
                    or expr.func.attr != "randint"
                ):
                    raise ValueError("Unknown legacy seed assignment")
            elif ast.literal_eval(arg) != value or type(
                ast.literal_eval(arg)
            ) is not type(value):
                raise ValueError(f"Literal mismatch: {node}:{key}")
        signature = (call.func.attr, hidden, {k: type(v) for k, v in inputs.items()})
        cls = entry["class_type"]
        if cls in schemas and schemas[cls][0] != signature:
            raise ValueError("Different schemas for same node class")
        schemas[cls] = (signature, make_proxy(cls, call.func.attr, hidden, inputs))
        seen[node] = target
        order.append((node, entry, id(stmt) not in in_loop))
    if set(seen) != set(graph):
        raise ValueError("Not every API node has a verified legacy call")
    mappings = {cls: pair[1] for cls, pair in schemas.items()}
    plan = WorkflowPlanner(mappings, {}).build_plan(
        order, graph, data["frontend_workflow"], queue
    )
    output = WorkflowRenderer().render(plan)
    compile(output, "offline-reexport.py", "exec")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("resident_script")
    parser.add_argument("output")
    args = parser.parse_args()
    output = reexport(args.resident_script)
    path = Path(args.output)
    with path.open("x", encoding="utf-8") as f:
        f.write(output)
    print(
        json.dumps(
            {
                "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "executed": False,
            }
        )
    )


if __name__ == "__main__":
    main()
