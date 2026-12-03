# Adapters & the Trust Ladder

Format dispatch lives in `adapters/__init__.py`, one module per reader beside
it. Each adapter implements one contract (`adapters/base.py`),
whose types are all in `schema.py`: `can_handle` (cheap recognition),
`inspect` (header → `Schema`), and `read_parts(path, request)` (the variables
a `ReadRequest` names, each cut to its part: a `GridRequest`'s `box` or a
`RowsRequest`'s `rows`). The base `read_parts` reads one variable at a time
through `read_part(path, location, request)`, which a reader whose library
reads part of an array overrides; a reader that cannot overrides
`read(path, location)` instead and the base class cuts the whole array with
`request.cut`. One that reads several arrays more cheaply together overrides
`read_parts` itself. All orchestration —
variable resolution, post-read cuts, ordering — is framework code in
`vislang/interpreter/load.py` + `narrowing.py`; a reader never sees a spec or a
Narrowing, only the ReadRequest that `Narrowing.read_request()` builds.
`inspect_file` turns the `Schema` into the `SourceInfo` the rest of the
pipeline carries.

## Readers beyond Sieve's own: the ledger (`readers.py`)

A reader the user or the session model wrote is the same thing as a built-in:
one `.py` file defining one `FormatAdapter` subclass (`reader_check.module_class`
refuses a file with none or several). It runs only when the sha256 of its file
is in the ledger, `paths.readers_dir()` (`<home>/readers`, or
`$VISLANG_READERS`): `ledger.json` lists the trusted hashes, each with its
format name, origin and a note, and the file itself is kept beside it as
`<sha256>.py`. That copy is what runs, and it must still hash to its name when
it is loaded. A hash reaches the ledger one of two ways:

- **origin `user`** — `sieve adapter add FILE`. The person who wrote or read it
  vouches for it, as for an edit to Sieve's own readers; no check is required.
- **origin `model`** — `submit_adapter(DATA, code)`. It must pass
  `reader_check.check` against the data file it was written for: it claims the
  file, `inspect` returns a `Schema` with variables and a grid or rows, and a
  narrowed corner read returns numbers in exactly the asked shape, equal to the
  same cells cut from a wider read. `sieve adapter test` runs the same check on
  request.

Names are what `inspect`, `save` and provenance call a format (and how a
`SourceInfo` finds its reader again), so they stay unique: a reader may not
take a built-in's name in any case, adding one under a listed name replaces
that entry, and a model's reader never replaces the user's. Editing a trusted
file changes its hash, so it runs only once it is added again. The old
adapters folder (`$VISLANG_ADAPTERS`), where any `.py` was trusted for being
there, is moved into the ledger once, as the user's.

When a source names no reader, `get_adapter` asks the user's readers (in the
order added), then the Tier-0 registry, then the model's readers; each takes a
file only when its own `can_handle` says so — precision is the author's job. A
reader from the ledger that claims a file and then fails in `inspect` hands the
file to the next reader (`inspect._inspect_with_ladder`), with a warning; its
error stands only when no other reader takes the file.

`source(uri, reader=...)` (and `inspect(path, reader=...)`) names a reader
instead: a built-in's name, a trusted reader's name or key (`sha256:<hex>`),
or the path of a reader file, which runs only if its hash is in the ledger —
naming a file never trusts it. A named reader is not asked `can_handle`. The
pin is part of the remote catalog's source id, and an output's provenance
records the hash of the reader file that read its input (`input.reader`).

**On a remote host** the caller's ledger stands in for the host's own.
`remote/ship.py` copies every trusted reader the run may use to
`~/.vislang/readers/<sha256>.py` once per host per process (one ssh round trip
carrying only the files not yet sent), and the executor is told
`--readers DIR --ladder user:<sha>,…,model:<sha>`; it loads each by hash
(`readers.use_shipped`) and refuses one whose bytes do not match. A plan names
a pinned reader by key, never by path. With an empty ledger and nothing pinned
no flags are sent, so an older remote checkout still serves every source
Sieve's own readers take.

`sieve adapter new` writes a template from `adapter_templates/` (`basic`:
`read()` returns the full array and the base `read_part` narrows it; `hdf5`:
subclasses `HDF5Adapter`, so reading, with its hyperslab pushdown, is
inherited through each `Variable.location`).

## The trust ladder
- **Tier 0 — installed, hand-written readers (full trust).** `yt` first (it
  auto-detects most simulation formats with proper fields/units), then magic-byte
  fallbacks: VTK (pyvista), HDF5 (h5py), netCDF-3 (netCDF4), FITS (astropy),
  GenericIO/HACC (pygio), and size-checked raw volumes (numpy memmap). Registry
  order is `[yt, VTK, HDF5, netCDF, FITS, GenericIO, npz, raw]`; first
  `can_handle` wins.
  VTK precedes HDF5 because `.vtkhdf` *is* HDF5 underneath and `HDF5Adapter`
  matches that magic regardless of extension — `VTKAdapter` only claims an
  HDF5-magic file that actually has a `/VTKHDF` root group, so plain HDF5 is
  unaffected. netCDF-4 is HDF5 underneath and stays with `HDF5Adapter`; the
  netCDF reader claims only the classic `CDF` signature (CDF-1, the 64-bit
  offset CDF-2, CDF-5). It lists coordinate variables (1-D, named after their
  dimension) as axes, not fields, and states a uniform geometry from them only
  when every grid axis is evenly spaced and increasing; otherwise the grid is
  placed in its cell indices. There is no netCDF-3 writer: a netCDF-3 source
  saved with no extension falls back to npz (with a note); `.nc` writes
  netCDF-4 when asked for.
- **Tier 1 — no built-in reader, but a trusted library exists.** `get_adapter`
  raises `NeedsAdapterError` and the `inspect` tool returns a `NEEDS_ADAPTER`
  handshake. The **session model** (not a separate API) identifies the format and
  writes a reader with that library — the same `FormatAdapter` contract as
  every other reader — then calls `submit_adapter`, which runs the hand-written
  check (`reader_check.check`) against the real file and, on pass, puts the
  file's hash in the ledger: future files of the format need no model at all.
  Guide: `vislang://instructions/writing-adapters`.
- **Tier 2 — headerless / handmade raw bytes with no library.** Generally NOT
  supported; raise `UnsupportedFormatError` rather than guess a byte layout. The
  one sanctioned exception is a **declared, verifiable convention**: the
  built-in `RawAdapter` parses `<name>_<nx>x<ny>x<nz>_<dtype>.raw` (the Open
  SciVis Datasets' naming: x fastest, little-endian) and **checks the file's byte
  count equals nx·ny·nz·itemsize** before reading anything; a mismatch raises.
  The filename + size check is the deterministic oracle. The file is
  memory-mapped, so a box or stride reads only the pages it touches.

## The binding path (custom HDF5) — `schema_binding.py`
For HDF5 the *container* is known (h5py reads any HDF5) but the *semantics* are
not. So: fingerprint the schema → cache hit reuses a frozen declarative binding
(no model) → miss shows a generic listing plus a `BINDING_AVAILABLE` offer, and
the **session model** proposes a JSON binding (data, not code) that MUST pass
`verify_binding` (a deterministic oracle against the file's own metadata) via the
`submit_binding` tool before it is frozen. Binding is optional enrichment — the
generic listing works without it. No exec, no run-and-pray. Guide:
`vislang://instructions/writing-bindings`.

## Readers ladder up; writers do not

The ladder above is for **reading**. Writing has no Tier 1: `save()` dispatches
to hand-written writers only (npz, HDF5, GenericIO, VTK), because a generated
writer has no deterministic oracle the way a generated reader does. A format you
can only read through a Tier-1 adapter can still be *converted out of* — past
`Schema` nothing knows what a file format is — it just cannot be written
back. See `vislang://instructions/soundness` for why it works this way.
