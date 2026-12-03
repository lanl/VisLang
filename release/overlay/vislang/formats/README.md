# Reading your data

Sieve reads HDF5, netCDF-4, VTK, GenericIO, NumPy `.npz`, FITS, raw binary
volumes, and anything yt can open. The library behind each format is an
optional install (see the main [README](../../README.md)).

**Sieve never guesses at a file.** If no installed reader recognizes your file,
`inspect` stops and says so instead of trying to decode it. If you work
through an AI agent, the agent can write a reader for the format using a
library you already have. Sieve tests that reader against your actual file and
trusts it only if it passes. After that, every file of that kind opens without
the agent.

**Your own readers.** `sieve adapter new <name>` writes a template; fill it
in, `sieve adapter add` it, and Sieve asks it before its own readers. It takes
only the files its `can_handle` accepts, so a reader for your lab's HDF5 layout
leaves every other HDF5 file to Sieve. Yours and an agent's are the same kind
of file, trusted by its hash: edit one and `add` it again to trust the change.

**Choosing the reader.** `source(path, "MySim")` reads a file with the reader
you name instead of the one Sieve would pick. Remote runs use the same readers;
Sieve copies them to the host for you.

**Friendlier names for HDF5.** Some HDF5 files show only raw paths such as
`PartType1/Coordinates`. An agent can propose a mapping to names like `x`,
`density` and `temperature`. Sieve checks the mapping against the file before
using it, and reuses it for every file with the same layout.

- Custom readers (yours or an agent's): [`instructions/writing-adapters.md`](../../instructions/writing-adapters.md)
- HDF5 names: [`instructions/writing-bindings.md`](../../instructions/writing-bindings.md)
- Why Sieve works this way: [`instructions/soundness.md`](../../instructions/soundness.md)
