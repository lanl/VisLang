# VisLang

A declarative DSL for reading, inspecting, narrowing, compressing, and rendering
scientific data — designed so that a language model can drive it safely.

You describe *what* you want from a dataset. The interpreter decides *how* to get
it: it reads the source's schema, checks your request against that schema before
touching any bulk data, fuses the narrowing into a single read, and only then
loads anything.

```python
render(subsample(source("/data/heptane_302x302x302_uint8.raw"), 2), cmap="green")
```

That is a complete program. It builds an AST; nothing executes until a *sink*
(`render` or `save`) asks for a result. A spec with no sink is a dry run — you
get the plan the interpreter inferred, and not one byte is read.

## Why it is shaped this way

Scientific datasets are large enough that a wrong guess is expensive. Two
principles follow:

**Check before you read.** A missing variable, a mistyped axis, or a region
outside the grid fails against the schema in milliseconds — not after a
twenty-minute load. Cost is estimated before the read, not discovered during it.

**Never guess at bytes.** A format is read by an installed, trusted library, or
by an adapter that has been verified against the real file and frozen, or not at
all. A language model may *propose* a reader; a deterministic verifier decides
whether it runs. Nothing is parsed on faith.

When the data lives on an HPC filesystem, the narrowing travels to the data
rather than the reverse: the interpreter ships the plan — as inert, validated
JSON, never as code — to a reducer running next to the files, and only the
reduced result comes back over the wire.

## The forms

Available in a spec with no imports:

| Form | Purpose |
|---|---|
| `source(uri, reader=None, positions=None)` | the dataset; a folder is a time series; `reader` names a trusted reader |
| `fields(node, keep)` | keep only these variables |
| `region(node, x=(a,b), …)` | crop to a box |
| `subsample(node, f)` | stride, uniformly or per axis |
| `threshold(node, "var > v")` | keep cells or particles matching a predicate |
| `timesteps(node, start, stop)` / `timesteps(node, [labels])` | an inclusive range, or exactly the listed timesteps, of a series |
| `compress(node, variables, error_bound)` | error-bounded compression |
| `save(node, path)` | **sink** — write out; an extension converts, else preserve |
| `render(node, cmap=, opacity=)` | **sink** — serve a viewer to the browser |

Written order is the promise: `threshold` then `subsample` samples the
survivors; the reverse thresholds the sample. How that order is *lowered* into
reads is the interpreter's business.

Full semantics live in [instructions/dsl-reference.md](instructions/dsl-reference.md).

## Install

```bash
pip install -e .              # the engine
pip install -e ".[all]"       # plus the optional format and render stack
pip install -e ".[vtk]"       # just the VTK reader/writer (pyvista + vtk)
```

`[vtk]` is needed where results are written and opened — a workstation running
ParaView — not on the compute node: the remote reducer ships its result as a
transient npz and conversion happens at the local sink.

`yt` and `pygio` (GenericIO) are conda packages in practice and come from your
environment. Missing readers are reported clearly rather than worked around.

**GenericIO writing needs an MPI-enabled pygio.** `write_genericio` lives only in
pygio's `pygio_impl` extension, which its CMake builds *only* inside
`if(MPI_FOUND)` — and `find_package(MPI)` does not find a conda MPI unaided, so
a default build silently yields a read-only pygio and still reports success.
Build it with the hint:

```bash
git clone https://git.cels.anl.gov/hacc/genericio.git && cd genericio
python -m pip wheel . --no-deps -w ./wheels \
    --config-settings=cmake.define.MPI_HOME="$CONDA_PREFIX" \
    --config-settings=cmake.define.CMAKE_C_FLAGS="-Dfdopen=fdopen"
```

Look for `-- Found MPI: TRUE` in the output. The second flag is macOS-only: the
vendored zlib 1.2.8 in `thirdparty/blosc` defines `fdopen` to `NULL` under
`TARGET_OS_MAC` (written for *classic* Mac OS), which clobbers the SDK's own
declaration. Writing does **not** require `mpirun` — MPI singleton init gives a
one-rank `COMM_WORLD` in a plain `python` process, which is exactly the single
unpartitioned file `save()` produces.

## Using it

**From an MCP client** (Claude Code and similar). Point the client at
`mcp_server.py`; it exposes `inspect`, `estimate_render_cost`, `run_pipeline`,
and the two handshake tools. `CLAUDE.md` is the always-loaded index and
`instructions/*.md` are exposed as `vislang://instructions/*` resources.

**From a terminal**, via the `sieve` CLI:

```bash
ln -s "$(pwd)/sieve" ~/.local/bin/sieve
sieve inspect /path/to/data.hdf5    # schema only, no bulk read
sieve estimate spec.py              # the plan and predicted cost
sieve execute spec.py               # run it
```

Every output carries a YAML record of how it was made — the spec, the input's
fingerprint, what came out, and a plain-words explanation of each step —
embedded in the file where the format allows and in a companion file where it
does not. See [instructions/provenance.md](instructions/provenance.md).

**From ParaView**: load `plugins/paraview/SieveParaView.py` (Tools → Manage
Plugins). *Sieve Source* shows a cheap overview of local or remote data; drag
the box of a *Sieve Detail* over a feature and it arrives at full resolution;
the time slider walks a folder's timesteps. Each step is a spec Sieve checks,
prices, caches and records — see [instructions/paraview.md](instructions/paraview.md).

Every front end calls the same engine in `vislang/server/cli_core.py`.

## Layout

```
vislang/
  dsl/          forms, the AST they build, and its JSON wire format
  formats/      the format boundary — readers, schemas, adapters, bindings
  interpreter/  plan, static-check, fuse, load, narrow, compress, estimate
  output/       the sinks: render to a browser, save to disk
  remote/       ship the narrowing to the data over ssh
  runtime/      caches, tracing, timing, and the spec sandbox
  server/       the MCP server, the sieve CLI, and `sieve api` (JSON) for GUIs
plugins/        the ParaView plugin (a thin client of `sieve api`)
bench/          case studies, session replay, figures
instructions/   the reference docs, also served as MCP resources
examples/       specs to start from
tests/          the suite; run any file directly
```

Each folder has a README with a file-by-file map; each `__init__.py` states the
rule that layer is responsible for. Nothing downstream of `formats/` knows what
a file format is.

## Copyright

© 2025. Triad National Security, LLC. All rights reserved.

This program was produced under U.S. Government contract 89233218CNA000001 for
Los Alamos National Laboratory (LANL), which is operated by Triad National
Security, LLC for the U.S. Department of Energy/National Nuclear Security
Administration. All rights in the program are reserved by Triad National
Security, LLC, and the U.S. Department of Energy/National Nuclear Security
Administration. The Government is granted for itself and others acting on its
behalf a nonexclusive, paid-up, irrevocable worldwide license in this material
to reproduce, prepare derivative works, distribute copies to the public, perform
publicly and display publicly, and to permit others to do so.

Released under the BSD-3 License — see [LICENSE](LICENSE).
