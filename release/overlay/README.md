# Sieve

Sieve, a declarative domain-specific language (DSL) and runtime system for scientific workflow data provisioning.
A Sieve spec allows users to specify what data to extract and abstracts away the implementation details on how to extract it.
A request is checked against the dataset's schema, different eligible operations are combined in to compute in a one read pass. When the data lives on a remote server,
the operations are performed next to the dataset and only the result is transferred back.

Here is a spec that crops a volume, samples it, and writes the result for a visualization tool to render:

```python
src = source("/abs/path/simulation.hdf5")
core = subsample(region(src, x=(0, 256)), 4)
save(core, "core.vti")
```

Each DSL form describes a step, where only `save` asks for a result. Before any expensive computation, the spec is cheaply validated against the source's schema and metadata.
Sieve is designed to be driven by an AI agent in collaboration with a domain scientist. The spec therefore runs in a sandboxed environment before it touches the data.

## Installation

Sieve runs on Python 3.10 or later. Install it into a virtual or conda environment of its own; the MCP server and the remote setup below both refer to that environment's path.

```console
$ git clone -b Sieve https://github.com/lanl/VisLang.git sieve
$ cd sieve
$ pip install -e ".[all]"
```

This installs two commands: `sieve`, for the terminal, and `vislang-mcp`, the MCP server for an AI assisted workflow. The `all` extra brings in every optional reader and writer (h5py, astropy, pyvista and vtk, netCDF4) and the browser viewer (k3d). To install less, name only the extras you need, such as `".[hdf5,vtk]"`.

Two readers are installed separately. yt, which opens many simulation formats, comes from PyPI. pygio, for GenericIO data, is built from source and needs a C++ compiler.

```console
$ pip install yt
$ pip install git+https://git.cels.anl.gov/hacc/genericio.git
```


## Usage with MCP

Register the MCP server with Claude Code, using the environment Sieve was installed into (`which vislang-mcp` prints the path):

```console
$ claude mcp add --scope user vislang -- /path/to/env/bin/vislang-mcp
```

With `--scope user`, Sieve is available in every project; otherwise the server is registered only for the folder the command ran in. Any other MCP client can launch `vislang-mcp` the same way.

A request can then be described in plain language. The agent inspects the data through Sieve's tools, writes the spec in `spec.py` in the working folder, and runs it, guided by the instructions the server serves alongside its tools. Starting Claude Code from inside the clone adds two things: the clone's `CLAUDE.md`, which holds the agent's working rules, and a guard in `.claude/settings.json` that makes Claude ask before running `salloc` and spending HPC time. The guard needs `jq` on your `PATH`.

## Usage from the terminal

Sieve works just as well without an agent. The sieve command runs on the same engine as the MCP server, and its reports read the same way. A typical session follows three steps: look at the data, check the plan, then run it.

```console
$ sieve inspect /abs/path/simulation.hdf5
$ sieve estimate spec.py
$ sieve execute spec.py
```

`inspect` reads only metadata, so it returns quickly even on a very large dataset. It lists the variables, dimensions and attributes a spec can refer to. `estimate` checks the spec against that schema and reports the plan and its cost without reading any data. A misspelled field or an out-of-bounds region shows up here within milliseconds, not after a long load. `execute` runs the spec.

`sieve` exits with a non-zero status whenever a report signals a failure or a hold, so it works in shell scripts and CI jobs. Run `sieve --help` for the full list of commands.

## Usage from ParaView

Sieve also comes as a ParaView plugin for exploring a dataset by eye: fetch a coarse overview, draw a box around a feature, and fetch only that box at full resolution.

1. In ParaView 6.1, open **Tools → Manage Plugins → Load New…** and pick `plugins/paraview/SieveParaView.py` from your Sieve clone.
2. Add **Sources → Sieve → Sieve Source**, set **Source** to a local path or an `ssh://host/path`, and press **Apply**. Sieve describes the data and what an overview would cost, without fetching anything. Press **Fetch Overview** to load it.
3. To zoom in, add **Filters → Sieve → Sieve Detail** to the overview, drag the box over a feature, and press **Apply**. To run a spec of your own, use **Sources → Sieve → Sieve Spec**.

The plugin runs on the same engine as the MCP server and the `sieve` command, with the same budgets, remote sessions and provenance. The [ParaView plugin README](plugins/paraview/README.md) covers setup, time series and the panel controls.

## Writing a spec

A spec borrows Python syntax, conventionally named `spec.py`. It needs no imports. Start from a `source`, narrow it with a chain of forms, and finish with a sink that says what to do with the result.

| Form | What it asks for |
|---|---|
| `source(uri)` | A dataset: a file, a folder of timesteps, or an `ssh://` path |
| `fields(d, ["rho", "temperature"])` | Only these variables |
| `region(d, x=(0, 256), ...)` | One part of the domain: index ranges on a grid, world coordinates on particles |
| `subsample(d, 4)` | Lower resolution, by a stride or a fraction |
| `threshold(d, "rho > 1e12")` | Only the places where a condition holds |
| `timesteps(d, 5, 12)` | An inclusive range of steps from a time series |
| `compress(d, ["rho"], 1e-3)` | Lossy compression within an error bound |
| `save(d, "out.vti")` | Write the result to disk |
| `render(d, cmap="viridis")` | Open the result in the browser viewer |

The order of a spec carries meaning. `threshold` followed by `subsample` samples the cells that passed the threshold, while the reverse order applies the threshold to a sample. Sieve keeps the order you wrote and still chooses its own way to read the data. You describe the result, and Sieve decides how to get it.

A spec without a sink is a dry run: Sieve reports the plan and the predicted cost and reads nothing. It is the cheapest way to try out an idea.

## Working with remote machines

Sieve connects through your system's `ssh`, so the hosts and aliases in `~/.ssh/config` work unchanged. The reduction runs next to the data, so the remote machine needs its own copy of Sieve. Install it the same way, with the extras for the formats your data is stored in (`hdf5` is always required):

```console
$ git clone -b Sieve https://github.com/lanl/VisLang.git ~/sieve
$ cd ~/sieve && pip install -e ".[hdf5]"
```

On a cluster, keep this copy on a filesystem the compute nodes share, usually your home directory.

Then tell your local Sieve where that copy lives. Create `.vislang/hosts.json` in the root of your local clone, with one entry per host, by name or ssh alias:

```json
{
  "myhost": {
    "python": "/home/me/miniconda3/envs/sieve/bin/python",
    "repo":   "/home/me/sieve"
  }
}
```

Open a session once:

```console
$ sieve connect myhost
```

`connect` also checks that the remote copy is in place and can run. If the host asks for a password, a dialog opens on your screen, and the password goes directly to OpenSSH. It doesn't passes through Sieve, or through the AI agent when you work over MCP. Every later command reuses the session until it expires, after eight hours by default.

### Running on a Slurm cluster

By default, the reduction runs wherever `ssh` lands, which on most clusters is a login node. To run it on a compute node instead, hold an allocation and let Sieve step into it. Start the allocation once:

```console
$ ssh myhost 'salloc --no-shell -J vislang -N 1 -p <partition> -t 2:00:00'
```

Then set two variables wherever Sieve runs: in your shell for the `sieve` command, or when registering the MCP server.

```console
$ export VISLANG_SRUN_JOBID=auto VISLANG_SRUN_NAME=vislang
$ claude mcp add --scope user -e VISLANG_SRUN_JOBID=auto -e VISLANG_SRUN_NAME=vislang \
    vislang -- /path/to/env/bin/vislang-mcp
```

Each run then finds the allocation named `vislang` and works inside it, without queueing a job of its own. When no allocation is running, the run stops before anything moves and reports `NEEDS ALLOCATION`. Over MCP, the agent proposes the `salloc` command and waits for your approval.

## Estimating the job cost

Before any bulk read, Sieve estimates the cost of a run from metadata alone. For remote data, it also measures the connection and predicts how long the transfer will take. A run that exceeds the budget stops before any data moves and reports `NEEDS CONFIRM` along with the estimate. You can then narrow the spec, or approve the run as it is:

```console
$ sieve execute spec.py --confirm
```

## Provenance

Every file that `save` writes carries a record of how it was made: the source and its fingerprint, the exact spec, the libraries involved, and the Sieve version. The record goes inside the file when the format has room for it, or in a small `.sieve-prov.yaml` file beside it. When the source is itself a Sieve output, the record links to its parent, so you can trace a chain of derived files back to the original data.

The `provenance` MCP tool reads a record back, and can also return just the spec, ready to run again. Set `VISLANG_PROVENANCE=0` to turn records off.

## Supported formats

| Format | Read | Write | Install |
|---|:-:|:-:|---|
| HDF5 (`.h5`, `.hdf5`, `.hdf`) | ✓ | ✓ | `hdf5` extra |
| netCDF-4 (`.nc`) | ✓ | ✓ | `hdf5` to read, `netcdf` to write |
| VTK (`.vti`, `.vts`, `.vtp`, `.vtk`, `.vtkhdf`) | ✓ | ✓ | `vtk` extra |
| GenericIO (`.gio`) | ✓ | ✓ | pygio, built from source (see [Installation](#installation)) |
| NumPy (`.npz`) | ✓ | ✓ | included |
| FITS (`.fits`, `.fit`, `.fts`) | ✓ | | `fits` extra |
| Raw binary volumes (`.raw`) | ✓ | | included |
| Formats readable by yt | ✓ | | `pip install yt` |

`save` chooses the output format from the file extension; converting between formats only takes a change of extension. If the extension isn't recognized, Sieve keeps the source's format.

## Adding a format

Sieve reads a file only when it has a reader for its format. To add a format, you write a reader: a single Python file, started from a template.

```console
$ sieve adapter new mysim               # writes mysim.py
$ sieve adapter add mysim.py            # trusts it
$ sieve adapter test /data/run1.h5      # inspects a file and checks a small read
```

The template asks for three methods: one that recognizes your files, one that describes a file without reading its data, and one that returns a variable as an array. For a layout stored inside HDF5, `--base hdf5` builds on Sieve's own HDF5 reader, so only the first two are needed. Your readers are asked before Sieve's own, and each takes only the files it recognizes. `sieve adapter list` and `sieve adapter which <file>` show which reader handles what. To choose the reader yourself, name it in the spec: `source("/data/run1.h5", "MySim")`.

`add` trusts the file by its hash and keeps a copy, so editing `mysim.py` afterwards changes nothing until you add it again.

Over MCP, the agent can write the reader for you. When `inspect` meets an unknown format, it returns `NEEDS_ADAPTER` with evidence about the file. The agent writes the same kind of file, using a library you already have, and Sieve trusts it only if it reads the actual file. The raw-volume reader began this way.

A remote run uses the same readers: Sieve copies them to the remote machine by hash, and the remote side runs only a file whose contents match. [instructions/writing-adapters.md](instructions/writing-adapters.md) covers both routes in full.

## Where to read next

- [examples/](examples/): short, annotated specs covering rendering, saving, time series, remote reduction and dry runs.
- [instructions/](instructions/): guides to the DSL, writing specs, custom readers, HDF5 bindings, rendering and provenance. MCP clients can read these guides directly from the server.
- [plugins/paraview/](plugins/paraview/README.md): the ParaView plugin, in full.