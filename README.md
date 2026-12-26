# ComfyUI-to-Python-Extension

![banner](images/comfyui_to_python_banner.png)

Build a workflow in ComfyUI, then walk away with runnable Python.

`ComfyUI-to-Python-Extension` turns visual workflows into executable scripts so you can move from node graphs to automation, experiments, and repeatable generation without rebuilding everything by hand.

This project supports:
- exporting from the ComfyUI UI with `Save As Script`
- converting saved API-format workflows with the CLI

## Install

Choose the setup that matches how you want to use the project.
This project supports Python 3.12 and newer.

### Web UI extension (`File -> Save As Script`)

For ComfyUI to recognize this project as an extension, the repo must be discoverable through ComfyUI's `custom_nodes` search paths.

Clone directly into `ComfyUI/custom_nodes`:

```bash
cd /path/to/ComfyUI/custom_nodes
git clone https://github.com/pydn/ComfyUI-to-Python-Extension.git
```

Or keep the repo elsewhere, then either:
- symlink it into `ComfyUI/custom_nodes`
- add its parent directory to ComfyUI's `custom_nodes` search paths via `extra_model_paths.yaml`

Example symlink setup:
```bash
git clone https://github.com/pydn/ComfyUI-to-Python-Extension.git
cd /path/to/ComfyUI/custom_nodes
ln -s /path/to/ComfyUI-to-Python-Extension ComfyUI-to-Python-Extension
```

Then install this extension into the same Python environment that launches ComfyUI.
The `pyproject.toml` file declares the package dependencies, but those dependencies still need to be installed into ComfyUI's runtime Python.

If you run ComfyUI from a source checkout with `uv`:

```bash
cd /path/to/ComfyUI
uv pip install -e ./custom_nodes/ComfyUI-to-Python-Extension
uv run python main.py
```

If you use the Windows portable build:

```
cd C:\path\to\ComfyUI_windows_portable\ComfyUI\custom_nodes\ComfyUI-to-Python-Extension
..\..\..\python_embeded\python.exe -m pip install -e .
```

Running `uv sync` inside `ComfyUI-to-Python-Extension` creates this extension's own `.venv`.
ComfyUI does not automatically import dependencies from that `.venv`; it imports custom nodes with the Python interpreter used to launch ComfyUI.

After installation, restart ComfyUI.

### CLI exporter / generated scripts

You can keep the repo anywhere for CLI usage and generated-script execution.

```bash
git clone https://github.com/pydn/ComfyUI-to-Python-Extension.git
cd ComfyUI-to-Python-Extension
uv sync
export COMFYUI_PATH=/path/to/ComfyUI
```

`COMFYUI_PATH` helps the exporter and generated scripts find the ComfyUI codebase. It does not, by itself, register this repo as a ComfyUI extension for the Web UI.
It also does not install ComfyUI runtime dependencies such as `torch` into the current Python environment.

`COMFYUI_PATH` is checked first. If it is not set, the exporter falls back to searching parent directories for a folder named `ComfyUI`.

If the CLI fails with `ModuleNotFoundError: No module named 'torch'`, run the command with the same Python environment that launches ComfyUI, or install ComfyUI's runtime dependencies into the environment you are using for the CLI.

For Windows portable builds, run the CLI with ComfyUI's embedded Python from the extension directory:

```
..\..\..\python_embeded\python.exe -m comfyui_to_python --input_file ".\workflow_api.json" --output_file ".\workflow_api.py"
```

## Web UI Export

In current ComfyUI builds, `Save As Script` is typically available under:

`File -> Save As Script`

The command downloads a generated `.py` file.
The current UI export uses the default filename `workflow_api.py` so it works in ComfyUI Desktop without relying on `prompt()`.

![Save As Script](images/save_as_script.png)

Notes:
- menu placement can differ between frontend versions
- the Web UI export uses a fixed default filename rather than asking for one interactively

## CLI Export

1. In ComfyUI, enable dev mode options if needed.
2. Save the workflow in API format: `File -> Export (API)`.
3. Run the exporter:

```bash
uv run python -m comfyui_to_python
```

Options:

```bash
uv run python -m comfyui_to_python \
  --input_file workflow_api.json \
  --output_file workflow_api.py \
  --queue_size 10
```

The legacy wrapper still works if you prefer it:

```bash
uv run python comfyui_to_python.py
```

Flags:
- `--input_file`: input workflow JSON, default `workflow_api.json`
- `--output_file`: output Python file, default `workflow_api.py`
- `--queue_size`: default execution count in the generated script, default `10`

![Dev Mode Options](images/dev_mode_options.PNG)

## Generated Scripts

Generated scripts depend on a working ComfyUI runtime.

If the repo is not inside ComfyUI, set:

```bash
export COMFYUI_PATH=/path/to/ComfyUI
```

The generated script is a workflow export. It does not automatically turn workflow inputs into command-line arguments.

Scripts exported directly from `File -> Save As Script` in the ComfyUI UI already include the frontend workflow metadata needed for drag-and-drop reimport. Images saved by those scripts can be dropped back into ComfyUI and reopen with the original workflow metadata.

Generated scripts reuse ComfyUI's runtime argument parser during bootstrap, so common ComfyUI memory flags such as `--highvram`, `--normalvram`, `--lowvram`, `--novram`, `--cpu`, and `--disable-smart-memory` can be passed directly to the exported `.py` file.

Lifecycle notes:
- exported scripts are single-shot workflow runners, not long-lived ComfyUI prompt servers
- they do not implement Web UI prompt/result caching across repeated service calls
- exported `main()` now performs best-effort ComfyUI model/cache cleanup in a `finally` block
- set `COMFYUI_TOPYTHON_UNLOAD_MODELS=1` or call `main(unload_models=True)` if an embedded or repeated-call host should aggressively unload models after each run instead of preserving them for reuse

## Troubleshooting

- unsupported Python version:
  use Python 3.12 or newer in the environment that runs the extension, then reinstall the extension dependencies there
- Web UI import fails after `uv sync`:
  `uv sync` in this repo installs dependencies into this repo's `.venv`, but ComfyUI loads custom nodes with its own Python environment. Install the extension into the Python interpreter that launches ComfyUI.
- Windows portable import fails after `uv sync`:
  ComfyUI portable uses its bundled `python_embeded` interpreter. From the extension directory, run `..\..\..\python_embeded\python.exe -m pip install -e .`, then restart ComfyUI.
- CLI fails with `No module named 'torch'`:
  the extension `.venv` may not have ComfyUI's runtime dependencies. Either run the CLI from the Python environment that launches ComfyUI, or make sure the target ComfyUI environment is installed and `COMFYUI_PATH` points to it.
- `Save As Script` not visible:
  check your current ComfyUI menu/frontend version and look under `File`
- `Save As Script` not visible after restart:
  make sure this repo is discoverable by ComfyUI through `custom_nodes` by cloning it into `ComfyUI/custom_nodes`, symlinking it there, or adding an external `custom_nodes` path in `extra_model_paths.yaml`
- save uses the default filename:
  rename `workflow_api.py` after download if you want a different local filename
- ComfyUI cannot be found:
  set `COMFYUI_PATH`
- models or paths are missing at runtime:
  verify the target ComfyUI install and its `extra_model_paths.yaml`

## Superfluid recipe round-trip (fork)

Each newly exported script embeds a versioned manifest, unique export UUID,
and SHA-256 of its canonical API graph, frontend graph and queue size.
The script can print its manifest or either graph without initializing CUDA:

```bash
python workflow_api.py --superfluid-describe
python workflow_api.py --superfluid-export-api > workflow_api.json
python workflow_api.py --superfluid-export-comfy > workflow.json
```

For untrusted scripts, do not run them. Extract literal data instead:

```bash
python tools/read_recipe.py workflow_api.py --format frontend_workflow
```

The generated runtime passes script identity, execution UUID and iteration
to compatible save nodes as extra metadata. The API prompt records the
realized seeds where supported by the upstream exporter. A recipe hash
identifies recipe data, not the integrity of arbitrary Python code; record
the full source hash and output blob hash separately in the job service.
Frontend reconstruction is available only if the frontend graph was supplied.
Cross-engine conversion is not implied by this manifest.

### Reproducible seeds

Exported scripts preserve literal and linked unsigned 64-bit seeds by default.
Set `SUPERFLUID_SEED_MODE=random` for explicitly randomized literal seeds;
linked seeds retain their upstream dependency in both modes. Integer and
decimal-string seed inputs remain typed. Compatible save nodes receive
`superfluid.realized_seeds` (decimal strings keyed by node and input) and
`seed_mode` metadata. This controls seed selection, not bit-identical GPU
determinism or arbitrary custom-node randomness.

### Controlled parameter patches

Set SUPERFLUID_PATCH_FILE to a JSON file with schema superfluid.patch.v1,
base_recipe_sha256 from --superfluid-describe, and changes containing
node, input, before, and after. Only existing scalar inputs explicitly
listed in patchable_inputs are accepted, with exact types and expected
values. Linked inputs, topology, no-ops, duplicates, and invalid seeds
are rejected. Patches require fixed seed mode. Actual Python calls read
the effective graph, including loader arguments. Original recipe remains
immutable; changed runs omit stale frontend metadata and retain the
effective API prompt, normalized changes and pre-execution prompt digest.
Node-specific bounds and allowed enum values still require backend validation.

### Saved image receipts

Generated scripts collect built-in SaveImage outputs from the returned UI
image list, hash actual PNG bytes, and write an atomic execution receipt
(default superfluid-<execution-id>.json; override SUPERFLUID_RESULT_FILE).
Each record includes node/batch/iteration, artifact SHA-256, exact byte
count, realized graph and upstream seed map. A single unambiguous upstream
seed is represented as a decimal string; no seed is invented for ambiguous
or nongenerative outputs.

Managed execution honors the existing RENDER_REQUEST, RENDER_OUTPUT_DIR
and RENDER_RESULT environment contract. The selected node/batch must exist
exactly once; managed queue_size must be 1. The coordinator stages the
files and owns the canonical Contact Card. Additional receipt provenance
is local evidence until explicitly ingested by the coordinator. Other
save-node formats, video and custom output adapters are not yet supported.

### Experimental lineage

The isolated SQLite WAL adjacency store in
comfyui_to_python/experiments/lineage.py distinguishes configurations (cfg:),
observations (obs:) and content-addressed artifacts (art:). Comparisons
require explicitly matching runtime, model/input asset references, output
selection and fixed seed policy; this does not prove that the declared
controls are true or that outputs are deterministic. Observations hash
actual local bytes and carry an evidence reference. Receipt verification
and central ingestion are separate future adapters.

A parameter-difference edge describes a comparison, not a causal or
historical derivation. Derivations require explicit observation IDs and
evidence. missing_intermediates proposes bounded subsets of changes
between observed endpoints, prioritizing single-factor tests. Candidates
remain unobserved until a real observation is recorded. No scheduling,
generation, shared database mutation or predicted quality is implied.

### Read-only evidence intake

Use the separate experiment database, never renderd's queue database.
The job adapter reads the fixed loopback coordinator and private artifact
origin, checks completed status, contiguous terminal events, manifest and
recipe byte hashes, matching output IDs and actual PNG hashes/lengths,
then records decoded PNG metadata. Direct PNG intake can match a local
benchmark output record, but does not confer coordinator job identity or
promotion eligibility. Runtime/model identities remain unverified until
independently captured. Intake does not create controlled configurations,
stage new artifacts, authorize promotion, or dispatch jobs.

From the checkout (Pillow required):

    python -m tools.ingest_evidence --db /path/to/lineage.sqlite job job:<ULID>
    python -m tools.ingest_evidence --db /path/to/lineage.sqlite png /path/to/image.png

The database retains records and references, not duplicate image blobs.
Direct PNGs still require durable artifact registration and a source
provenance policy before managed promotion.

### Blind and informed evaluations

The evaluation module creates two neutrally named, metadata-free PNG
presentations and retains the randomized identity mapping privately in
the experiment database. Original artifact bytes and presentation hashes
are distinct. Prepare a blind task using two evidence IDs, an objective,
and a new output directory; use --local evidence:id=/path/to/image.png for
a direct PNG not registered in the artifact store.

    python -m tools.evaluate_experiment --db /path/to/lineage.sqlite blind LEFT RIGHT --objective "Compare detail" --out /path/to/blind
    python -m tools.evaluate_experiment --db /path/to/lineage.sqlite submit TASK --evaluator MODEL_OR_SESSION --response response.json
    python -m tools.evaluate_experiment --db /path/to/lineage.sqlite inform TASK --out /path/to/informed

Attach A.png and B.png from the blind bundle with its PROMPT.txt. For the
informed phase use the same presentation images, the informed PROMPT.txt,
and EVIDENCE.json. The informed task references immutable blind responses
and recorded parameter differences; unmatched topology is identified as
such. Evaluator judgments and alternative hypotheses are stored separately.
No external calls, fabricated evaluations, automatic consensus or causal
claims are made by this module.

### Recommendation engine

Given two observed configurations with matching declared controls, the
read-only recommendation engine ranks missing subset configurations by
the number of new single-parameter comparisons against observed neighbors.
Ties favor fewer changes from the source. It separately recommends
replication where fewer than two execution IDs exist. Recorded A/B
assessments are oriented to the endpoints and preserved individually
rather than aggregated. The ranking measures information opportunities,
not expected image quality, and does not dispatch jobs.

    python -m tools.recommend_experiments --db /path/to/lineage.sqlite SOURCE TARGET --limit 12

The output changes are relative to the source configuration, not an
executable patch against the original recipe. Verified controls and
backend parameter validation remain separate prerequisites.

### Low-memory upgrade of an existing resident export

A legacy Python export from the resident ComfyUI /saveasscript endpoint can
be re-rendered without importing ComfyUI or executing the legacy script:

    python -m tools.reexport_resident LEGACY.py OUTPUT.py

This narrowly scoped AST adapter checks each graph node, literal argument,
link and supported legacy seed assignment against the original graph and
regenerates code with the current exporter. Unsupported call structures
are rejected. This is not a general Python converter or a substitute for
runtime validation against the installed node implementations. The output
must be tested before managed execution. The i9ES PromptServer compatibility
delta is preserved in this development branch; live deployment is separate.

### Compile a variation

Use a target API graph, or a recommendation's configuration object with
--candidate, to produce a base-recipe-bound patch and reconstructed API
graph. The tool verifies candidate identity and patchable inputs, and
records the original script's SHA-256. It reconstructs a frontend graph
only for explicitly supported widget layouts that match the original
API values; otherwise it omits the frontend and records the reason.

    python -m tools.compile_variation SOURCE.py TARGET.json --out NEW_DIRECTORY

Apply patch.json with SUPERFLUID_PATCH_FILE to the original script.
API validation, deployment, actual execution and proof of unchanged
model/runtime controls remain separate steps.

### Managed Python input binding

A generated script launched by renderd requires all four RENDER_REQUEST,
RENDER_RESULT, RENDER_OUTPUT_DIR and RENDER_INPUT_DIR variables. It checks
the staged entrypoint bytes against the registered artifact and the recipe
digest against its manifest. For supported LoadImage/LoadImageMask nodes,
the script checks the explicit binding and file digest before execution,
uses the attempt-local ComfyUI input directory, and rechecks the input
after execution. It records exact bindings and restores the previous
input directory. Fixed, unambiguous seeds are required and the selected
output's realized seed must match the request. Ambient parameter patches
are not accepted in managed execution: materialize a new script before
registration. A profile patch reference is provenance, not an instruction
to execute or fetch a patch. Other loader types and full runtime acceptance
remain outside this initial adapter.

### Isolated renderd integration acceptance

On the render host, run the installed worker, queue store and supervisor
against a temporary store and a small CPU-only ComfyUI-compatible runtime
fixture:

    python -m tools.accept_renderd_fixture --worker-root /path/to/renderd/v1 --receipt NEW_RECEIPT.json

This exercises real staging, handler selection, child-process dispatch,
terminal evidence, result collection, PNG byte identity, seed rejection,
and queue events. The fixture does not contact the live renderer or load
the actual ComfyUI runtime. Its ephemeral artifact store is deleted;
the acceptance receipt retains the observed manifest and output evidence.

### Materialize immutable managed variations

Regenerate older resident exports using the current exporter, then run:

    python -m tools.materialize_variation SOURCE.py TARGET.json --out NEW_DIRECTORY

The target may also be a validated recommendation configuration with
--candidate. The tool checks the base and scalar changes, verifies
current managed helpers and runtime prompt lookups, replaces only the
three recipe literals, checks nonrecipe AST equality and roundtrips the
result. It writes entry.py and materialization.json with a new recipe
and script identity, parent script and recipe hashes, and exact changes.
The lineage is retained in embedded metadata and output receipts.
Only use trusted exporter output; static checks are not a sandbox or
proof of runtime behavior. The new script requires separate artifact
registration and runtime acceptance; no job is submitted by this tool.

### Private static evidence gallery

Export a read-only evidence snapshot without starting a service:

    python -m tools.export_gallery --db /path/to/lineage.sqlite --out NEW_DIRECTORY --local evidence:id=/path/to/direct.png

The gallery retains exact original image bytes and per-observation JSON,
checks byte identity and decoded PNG metadata, and shows directional
recorded graph comparisons. Python computes the differences to preserve
uint64 seed precision. The HTML has no external assets, no network
requests, no submission controls and no blind task identity mappings.
Open index.html locally; verify MANIFEST.sha256 from the snapshot root.
The snapshot is private because original images and evidence include
generation metadata. At most 64 observations per snapshot are supported.

### Gallery evaluation handoff

Select two images and an objective in the private gallery, then copy
the generated selection JSON into a file. Prepare a blind bundle using:

    python -m tools.evaluate_experiment --db /path/to/lineage.sqlite from-gallery selection.json --gallery /path/to/gallery --out NEW_DIRECTORY

The handoff verifies evidence identity and exact gallery image bytes.
Share only A.png, B.png and PROMPT.txt with an independent blind
evaluator, not the gallery or selection request. Store the returned
assessment using the existing submit command. Informed assessments
are displayed separately for the selected pair in a newly exported
gallery; pending blind mappings and blind judgments are not displayed.
The gallery is a snapshot, not an automatic submission interface.

### Reconcile observed configurations

Use the trusted owner-local generated script, output receipt and exact
PNG bytes to admit an ingested observation into a comparison stratum:

    python -m tools.reconcile_experiment --db /path/to/lineage.sqlite EVIDENCE_ID --image OUTPUT.png --receipt RECEIPT.json --script ENTRY.py --node SAVE_NODE

The adapter matches receipt and PNG execution metadata, realized graph,
fixed scalar seeds, input bindings and internally consistent bracketed
control evidence. Managed records also require matching coordinator job
and script artifact identity. It atomically stores receipt bytes and the
configuration/observation association and rejects conflicting execution
coordinates. A local manifest match is not proof of the executed code;
partial control capture is not exhaustive runtime attestation. For materialized recipes, supply every parent script using repeated
--parent PATH arguments. Each parent byte hash, manifest identity,
nonrecipe AST and exact transformation is checked; the verified root
recipe digest becomes the comparison stratum. Without parent files,
the immediate recipe retains its own stratum. Supply the chain at
first admission; existing immutable execution bindings cannot be
reassigned by replay. Historical images without matching receipts
remain unclassified.
