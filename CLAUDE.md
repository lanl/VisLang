# VisLang

VisLang is a **declarative DSL** for reading, inspecting, narrowing, compressing,
and rendering scientific data. You (the model) collaborate with a human by
**writing and editing a small Python "spec"** built from DSL *forms*; the
`run_pipeline` tool executes it. The spec is the shared artifact — keep it small
and legible, in one file named `spec.py`, edited in place (never a new file per
request).

This file is the concise map. Read the pointed-to `instructions/*.md` (also
exposed as `vislang://instructions/*` resources) when you need depth.

## The model: forms describe a goal; the interpreter decides how

A form does **not** run anything — it builds an AST node. Only a **sink**
(`render` or `save`) triggers execution. On run, the interpreter
(`vislang/interpreter/planner.py`):

1. **inspects** the source for its schema,
2. **static-checks** the request against that schema *before any bulk read*
   (does the axis/variable exist? is the range in bounds?),
3. **fuses** the structural narrowing into one read (crop + stride + projection
   pushed down together; value cuts apply right after, in written order),
4. **materializes** and runs the sink.

Form order is the promise; how it's lowered is the interpreter's choice. A spec
with no sink is a **dry run** — you get the inferred plan, nothing is read.

## The forms (available in a spec with no imports)

`source(uri, reader=None, positions=None)` — `reader` names a trusted reader
(a name, `sha256:` key, or reader file) instead of letting Sieve pick ·
`fields(node, keep)` · `region(node, x=(a,b), …)`
— in the data's own coordinates, the ones ParaView shows (world on points and on
a grid that states its origin/spacing or points; cells on a grid that does not);
`coords="world"|"cells"` pins them — (or by centre: `region(node, center=…, size=s)`, box = centre ± size/2, where
`center` is `(x,y[,z])` — stays put, on a file or every timestep — or rows
`[(step, x,y[,z][, size]), …]` — a box per timestep, a row's size overriding
`size=` — or `"f.csv"` with those columns; several **named boxes** with
`center={tag: either}`, `size=` then a number or `{tag: s}` — `save` writes one
output per tag, `<dir>/<tag>/…`; or by bounds: `region(node, bounds=…)`, the
same shapes with a `(lo, hi)` pair per axis in x, y[, z] order in place of a
centre — `((xlo,xhi),(ylo,yhi)[,(zlo,zhi)])`, rows `[(step, (xlo,xhi), …), …]`,
`"f.csv"` with `[tag,][step,]xmin,xmax,ymin,ymax[,zmin,zmax]`, or `{tag: either}`
— exactly the `x=(lo,hi)` box at each timestep, no `size=`; centre and bounds
tags may share one region as two dicts with different tags)
· `subsample(node, f)` / `subsample(node, x=…, y=…)` · `coarsen(node, f, how="mean"|"min"|"max")`
(grids: one value per block of cells, post-read; a subsample must precede it) · `threshold(node, "var > v")`
· `timesteps(node, start, stop)` or `timesteps(node, [labels])` · `compress(node, variables, error_bound)` ·
`save(node, path)` [sink] · `render(node, cmap=None, opacity=None)` [sink]. Full
semantics: `instructions/dsl-reference.md`; how to author well:
`instructions/authoring-specs.md`.

```python
render(subsample(source("/abs/path/heptane_302x302x302_uint8.raw"), 2), cmap="green")
```

**Folders are timeseries.** A `source` pointing at a folder is a time series — one
file per timestep, named `…#N` (N = timestep). This holds whether the folder is
**local or remote** (a remote folder is detected with a metadata-only `stat` over
ssh, then its `#N` files are mapped over next to the data). The interpreter maps
the rest of the chain over the timesteps; `timesteps(node, start, stop)` picks an
inclusive `#N` range, `timesteps(node, [labels])` exactly those `#N`. `render` over a series isn't supported (select one timestep,
or save the range); `save` writes one file per timestep. Multi-file loading lives
in `vislang/output/save.py` + `planner._plan_folder` (local) /
`planner._plan_remote_folder` (remote, reducing each timestep next to the data;
the remote only cuts and returns arrays — every file is written locally by
`save`, so each carries its provenance record. With no `fields()` the request
is every variable of timestep 0's schema).

**`save` converts on request, else preserves the source's format.** The output
path's extension wins if known (`.npz`/`.hdf5`/`.gio`/`.vti`/`.vts`/`.vtp`/
`.vtk`/`.vtkhdf`), else the source's original format (HDF5, npz, GenericIO, and VTK
today; npz fallback, with a note, for formats without a writer or for a result
the target can't hold). So **an extension IS the conversion request** —
including over a timeseries, where it names the per-timestep format and the
directory takes the stem (`save(series, "roi.vti")` → `roi/timestep#N.vti`).
Two rules: **writers are Tier-0 only** (convert *out of* an LLM-read format,
never *into* one — there is no oracle for a generated writer), and conversion
**never resamples** (grid↔points raises; that is a computation, not a format
change). VTK covers grids (ImageData/Rectilinear/Structured) and point sets
(PolyData); `.vtu` is refused in both directions. A cropped grid carries
a `geometry` (on `SourceInfo`, then the `Cut`) — origin+spacing for a uniform grid, or every point's
position for a curvilinear one (a `.vts`, e.g. terrain-following, whose z
differs per column) — never synthesized in physical units, cut by the narrowing
in `materialize`. A grid that states no geometry (HDF5, raw) is placed in its
source's cell indices instead (origin = the cut's first cell, spacing = its
stride, marked `sieve_in_cells` and recorded as `units: source cells`), so an
overview and a detail cut overlay in ParaView and a saved cut is re-cut in its
source's numbering — no physical position is claimed. Geometry is fetched +
cached with the data on remote routes (as the `sieve_geometry` piece). So output lands where the cut actually was and ROIs
across timesteps align: a curvilinear grid is written as `.vts` (and refused as
`.vti`, which can only hold origin+spacing); `.npz` keeps either form under
reserved `sieve_*` keys, which the Tier-0 npz reader reads back. A
`.vti`/`.vts`/`.vtp` series also carries each file's `#N` as `TimeValue` plus a
`<dir>/<dir>.pvd` index, so ParaView opens it — named boxes included, gaps and
all — as one time-aligned dataset.

## MCP tools (called directly, not written in a spec)

- **`inspect(filepath, positions=None, reader=None)`** — read a file's schema (metadata only).
  Use it before writing a spec. It may return one of two **handshakes** instead
  of a schema (see below).
- **`submit_adapter(filepath, module_code)`** — check a reader you wrote for an
  unrecognized format against the real file and trust its hash (answers a
  `NEEDS_ADAPTER` handshake).
- **`submit_binding(filepath, binding_json)`** — verify + freeze a semantic
  binding you wrote for an HDF5 file (answers a `BINDING_AVAILABLE` offer).
- **`estimate_render_cost(filepath)`** — predict browser payload + disk-read cost
  and recommend a narrowing, metadata only.
- **`run_pipeline(spec_path)`** — execute `spec.py`.
- **`provenance(filepath, spec_only=False)`** — read the derivation record an
  output carries, and check whether its source has changed since.

## ParaView front end

`plugins/paraview/SieveParaView.py` — Sieve Source (overview), Sieve Detail
(the native box → `region(..., coords=)`), Sieve Spec (typed) — a thin client
of `sieve api` (`vislang/server/api.py`, JSON in/out over the same `run_spec`,
gates and records; specs composed by `vislang/dsl/compose.py`). Each ParaView
session writes `.vislang/paraview/<id>/session.jsonl` — every request with its
spec, holds, bytes, reuse and run id; `bench/replay_session.py` replays it
(cold / warm / no-catalog / full-download) for the evaluation. →
`instructions/paraview.md`

## The LLM lives in *this* session — no external API

VisLang's LLM judgment runs on the **session model (you)**, never a separate API.
Because an MCP tool cannot call back into the session model, judgment happens via
a **handshake**: a tool returns evidence + a request; you reason (reading the
relevant `instructions/*.md`); you call a follow-up `submit_*` tool that runs a
**deterministic verifier** and freezes the result. Two cases today:

- **Unknown format** → `inspect` returns `NEEDS_ADAPTER` (format evidence). You
  write a reader (one `FormatAdapter` subclass) and `submit_adapter`; the check
  against the real file is the trust step, and its hash goes in the ledger.
  Guide: `instructions/writing-adapters.md`.
- **HDF5 with only a generic listing** → `inspect` appends `BINDING_AVAILABLE`
  (the schema tree). You propose a binding JSON and `submit_binding`;
  `verify_binding` against the file's own metadata is the oracle. Optional
  enrichment. Guide: `instructions/writing-bindings.md`.

LLM-derived artifacts (adapters, bindings) are established at **authoring time**
via `inspect`; the **run path is cache-only** and errors if one is missing.

## Program flow / where things live

The code is one package, `vislang/`, whose subfolders follow the pipeline. Each
folder has a `README.md` with a file-by-file map, and each `__init__.py` states
the rule that layer owns — read those first when working inside a folder.

- **Spec → AST** — `vislang/dsl/`: `forms.py` (form constructors), `nodes.py`
  (node types + the per-run sink registry), `ast_serialize.py` (AST ⇄ JSON and
  the strict validator used on the wire).
- **Run** — `vislang/server/`: `mcp_server.py` `run_pipeline` execs the spec
  under the sandbox, collects sinks, calls `plan_pipeline` per sink. `cli.py` is
  the `sieve` terminal twin; both are thin over `cli_core.py`.
- **Plan/execute** — `vislang/interpreter/`: `planner.py` (site dispatch
  `_plan_remote` / `_plan_local`, inspect → `validate_narrowing` static check →
  classify/lower forms → fuse into one `Narrowing` → `materialize` → compress →
  sink), `narrowing.py` (selection primitives), `load.py` (universal
  load/materialize → a `Cut`, `cut.py`: the arrays read and where they sit,
  which every sink takes), `compress.py`, `estimate.py`, `explain.py`.
- **Formats** — `vislang/formats/`: `schema.py` is the whole reader
  interface — a reader's `inspect` returns a `Schema` (its `Variable`s, grid
  shape or row count, geometry, attributes) and its `read_parts` is handed a
  `ReadRequest` — the variables, and either a `GridRequest` box or a
  `RowsRequest`'s rows — nothing else. `inspect.py`
  `inspect_file` → `adapters.get_adapter` (the trust ladder) → the reader's
  `Schema` → `SourceInfo.from_schema` in `source_info.py` (what the rest of
  the pipeline carries). `geometry.py` says where a grid's samples sit —
  `Uniform`, `Curvilinear`, `CurvilinearUnread`, `CurvilinearSample` or None —
  and how a cut, a coarsening and a world box act on it.
  `adapters/` holds the Tier-0 readers, one module each (yt, VTK, HDF5, netCDF-3, FITS,
  GenericIO, npz, size-checked raw) and `NeedsAdapterError`. Every other
  reader — the user's or the model's — is the same contract in one `.py` file,
  trusted by its sha256 in the ledger (`readers.py`: `sieve adapter
  new|add|list|which|test|remove`, templates in `adapter_templates/`; the
  user's asked before Sieve's own, the model's after; a remote run ships them
  by hash, `remote/ship.py`). `reader_check.py` is the one check — required by
  `submit_adapter`, run on request by `sieve adapter test` — and the format
  evidence for the handshake; `schema_binding.py` HDF5 semantics.
  → `instructions/adapters.md`, `instructions/soundness.md`.
- **Sinks** — `vislang/output/`: `render.py` (headless k3d → browser;
  `instructions/rendering.md`), `save.py` (format-preserving writer).
- **Remote** — `vislang/remote/`: `download.py` (ssh/rsync/scp + probes),
  `reduce.py` (ship the narrowing prefix next to the data), `executor.py` (the
  remote reducer), `hosts.py` (per-host config), `catalog.py` (local extent
  cache: `need − have = fetch`).
- **Provenance** — `vislang/runtime/provenance.py`: the YAML record
  (`sieve-provenance/2`, laid out as `prov-ex/`) every `save()` attaches to its
  output: the spec, the input's fingerprint, the output's `data_sha256`, the
  Sieve build, and an explanation rendered from fixed per-form templates (never
  by a model). Embedded in HDF5/netCDF attributes, VTK field data or an npz
  key; a `.<name>.sieve-prov.yaml` beside the file where the format has no safe
  slot (GenericIO, legacy `.vtk`). A derived output links its parent by
  `data_sha256`. Read it with the `provenance` MCP tool.
  `VISLANG_PROVENANCE=0` disables it. → `instructions/provenance.md`
- **Run records** — `vislang/runtime/`: `trace.py` (human narration →
  `.vislang/trace.log`) and `timing.py` (the same runs as data →
  `.vislang/timings.jsonl`: per-phase seconds/bytes, ssh round trips, remote job
  launches, predicted-vs-actual, catalog reuse). `VISLANG_TIMING=0` disables it;
  `bench/summarize.py` turns the JSONL into tables/CSV (`--csv DIR`).
  Also `sandbox.py` (spec code is untrusted — it never runs under a bare `exec`)
  and `paths.py` (the one place that decides where caches live; import
  `REPO_ROOT` from it rather than counting `..` from your own `__file__`).

`mcp_server.py`, `cli.py`, and `vislang_exec.py` at the repo root are thin
launchers, so `.mcp.json`, the `sieve` symlink, and the ssh command the remote
reducer is invoked with all keep pointing at stable paths. Put logic in the
package, never in them.

## Non-negotiable principles

1. **Soundness over guessing.** Never hand-parse raw bytes; never trust generated
   code on faith. You *propose* a verifiable artifact; a deterministic check
   validates it; only verified, frozen artifacts run. → `instructions/soundness.md`
2. **Use trusted readers, in tiers.** The user's readers → installed library →
   the model's checked readers → (headerless raw) only via a size-checked
   filename convention; else raise. A reader outside Sieve runs only while its
   file's hash is in the ledger — naming it in a spec trusts nothing.
3. **Rendering is headless.** No GPU/X on compute nodes; the look is set in the
   spec. The lever for a cheap overview is `subsample`/`region`, never `compress`.
4. **Write minimal specs** to the single `spec.py`; one concern per line; narrow
   large grids so the browser stays responsive.

Where the project is headed: `instructions/roadmap.md`.

## Environment

The MCP server runs under a conda env with the science stack; use that
interpreter for checks, not a bare `python`. Locally that env is the one
`.mcp.json` points at (`vislang`); the HPC side has its own (`autoviz`) — the
two names are unrelated, so read the path rather than assuming. `sieve` picks
the same interpreter, overridable with `VISLANG_PYTHON`.

Remote compute targets an HPC host over ssh — see `vislang/remote/reduce.py` for
the `VISLANG_*` env knobs (remote python/repo, srun placement, cache root,
binding mode).

**No auto-allocation — propose, don't grab.** In srun mode
(`VISLANG_SRUN_JOBID=auto`) a remote reduce `srun`-steps into a *held* Slurm
allocation and never creates one (never `sbatch`). When a run reports no
allocation (`Status: NEEDS ALLOCATION`; nothing was shipped or copied) —
**propose** the command to the user and let them approve it; an allocation
spends real, shared HPC time, so never run it silently:

    ssh <host> 'salloc --no-shell -J vislang -N 1 -p skylake-gold -t <walltime>'

`-J vislang` MUST match `VISLANG_SRUN_NAME` and `--no-shell` holds it for reuse,
or auto-discovery won't find it. Recommend `-p skylake-gold`; never guess
`general`; confirm the partition + walltime with the user. Once it is RUNNING,
re-run the spec — every timestep then steps into the same held allocation.

**Each gate has its own approval** (`vislang/interpreter/approval.py`):
`confirm=True` approves the priced plan's cost and nothing else — over the
wire, and, for a remote run, the bytes it reads next to the data (`read on the
server`, held over `VISLANG_BUDGET_READ_BYTES`, default 100 GiB: a block
reduction can read a terabyte to send megabytes);
`without_allocation=True` goes on with no allocation (the run then falls back to
copying whole files — only the selected timesteps of a folder); `allow_fetch=True`
approves such a fallback copy when it is over budget. Never pass any of them
without the user's say-so for that specific hold. `inspect` never copies data:
a schema only a copy could read is reported as `SCHEMA UNAVAILABLE` with its
size (`allow_fetch=True` to copy it, on approval).
