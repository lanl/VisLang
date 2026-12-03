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
| `readers.py` | the reader ledger: readers beyond Sieve's own (the user's, the model's), trusted by the sha256 of their file and kept as copies under it; naming a reader (`resolve`), the ladder's two ends, `add`/`submit`/`remove`/`new`/`which`, and the readers a remote executor was shipped |
| `reader_check.py` | the one check a reader passes — `submit_adapter` requires it, `sieve adapter test` runs it — and the format evidence a model is shown |
| `adapter_templates/` | the starter files `sieve adapter new` copies (`basic`, `hdf5`) |
| `schema_binding.py` | semantic bindings for HDF5 files that only expose a generic tree |

## The rule

Every reader is one `.py` file defining one `FormatAdapter` subclass. Sieve's
own (`adapters/`) are trusted as part of the package; any other runs only when
the sha256 of its file is in the ledger (`readers.py`), which it reaches when
the user vouches for it (`sieve adapter add`) or when it passes the check
against a real file (`submit_adapter`). A file is never trusted for where it
sits or because a spec names it. When a source names no reader, the ladder
asks, never inspecting bytes and hoping:

1. the user's readers, each deciding by its own `can_handle`
2. an installed, trusted library (`adapters/`; headerless raw only through a
   size-checked filename convention)
3. the model's readers, which passed the check
4. otherwise raise `NeedsAdapterError`

`source(uri, reader=...)` names a reader instead — a name, a key
(`sha256:<hex>`), or a trusted reader file — and skips the ladder.

This ladder is for **reading**. Writing has no Tier 1 — `save()` dispatches to
hand-written writers only — because a generated writer has no deterministic
oracle the way a generated reader does. A Tier-1 format can be converted *out
of* (past `Schema` nothing knows what a format is), never *into*.

Rung 3 is why the handshake exists. A session model may *propose* a
reader or a binding; it never gets to bless one. `reader_check.check` runs the
proposed reader against the real file and `verify_binding` checks a proposed
binding against the file's own metadata. Only what passes is written down, and
the run path is **cache-only** — it reads trusted artifacts and errors if one is
missing, so nothing is generated mid-run.

Writing one: [`instructions/writing-adapters.md`](../../instructions/writing-adapters.md)
· [`instructions/writing-bindings.md`](../../instructions/writing-bindings.md)
· why it works this way: [`instructions/soundness.md`](../../instructions/soundness.md)
