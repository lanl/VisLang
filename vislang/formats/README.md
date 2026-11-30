# `formats/` — the format boundary

Files in, `Schema` out. This is the last layer that knows what a file
format is; everything downstream is format-blind. A reader gets a
`ReadRequest` and nothing else from the layers above.

| File | What it holds |
|---|---|
| `inspect.py` | `inspect_file` / `inspect_source` — schema only, no bulk read |
| `series.py` | `describe_series` — a timeseries' `#N` labels in a few words (runs, steps, gaps); standard library only, shared with the ParaView panel |
| `schema.py` | the reader interface: `Schema` and `Variable` (what `inspect` returns), `ReadRequest` — a `GridRequest` or a `RowsRequest` — (which variables a read is asked for, and which part) |
| `adapters/` | the trust ladder that picks a reader (`__init__.py`), the reader contract `FormatAdapter` and its errors (`base.py`), and the Tier-0 readers, one module each (yt, VTK, HDF5, netCDF-3, FITS, GenericIO, npz, size-checked raw) |
| `source_info.py` | `SourceInfo`, what every layer above knows about a source before reading it: a reader's Schema, flattened, plus the coordinate variables |
| `geometry.py` | where a grid's samples sit — `Uniform`, `Curvilinear`, `CurvilinearUnread`, `CurvilinearSample` or None — and how a cut, a coarsening and a world box act on it, with its array and JSON encodings |
| `user_adapters.py` | readers the user wrote by hand: load the adapters folder, add/remove/new, and the `which`/`test` checks behind `sieve adapter` |
| `adapter_templates/` | the starter files `sieve adapter new` copies (`basic`, `hdf5`) |
| `llm_adapter.py` | the Tier-1 handshake: gather evidence, conform a proposed reader, freeze it |
| `schema_binding.py` | semantic bindings for HDF5 files that only expose a generic tree |
| `generated_adapters/` | frozen, verified adapter modules, loaded by path at run time |

## The rule

Readers the user wrote (`user_adapters.py`) are asked first, each deciding by
its own `can_handle`; the person who wrote one vouches for it. After them,
readers are chosen by a trust ladder, never by inspecting bytes and hoping:

1. an installed, trusted library (`adapters/`; headerless raw only through a
   size-checked filename convention)
2. a verified, frozen adapter from `generated_adapters/`
3. otherwise raise `NeedsAdapterError`

This ladder is for **reading**. Writing has no Tier 1 — `save()` dispatches to
hand-written writers only — because a generated writer has no deterministic
oracle the way a generated reader does. A Tier-1 format can be converted *out
of* (past `Schema` nothing knows what a format is), never *into*.

Rung 2 is why the handshake exists. A session model may *propose* a
reader or a binding; it never gets to bless one. `conform_and_freeze` runs the
proposal against the real file and `verify_binding` checks a proposed binding
against the file's own metadata. Only what passes is written down, and the run
path is **cache-only** — it reads frozen artifacts and errors if one is missing,
so nothing is generated mid-run.

Writing one: [`instructions/writing-adapters.md`](../../instructions/writing-adapters.md)
· [`instructions/writing-bindings.md`](../../instructions/writing-bindings.md)
· why it works this way: [`instructions/soundness.md`](../../instructions/soundness.md)
