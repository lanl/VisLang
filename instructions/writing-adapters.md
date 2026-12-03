# Writing a reader

There are two ways to add a format Sieve does not read: write the reader
yourself, or let an AI agent write one when `inspect` returns `NEEDS_ADAPTER`.
Either way the result is the same thing: one Python file defining one
`FormatAdapter` subclass, the contract Sieve's own readers implement. The two
routes differ only in who vouches for the file.

## What a reader is

```python
import numpy as np
from vislang.formats.adapters import FormatAdapter
from vislang.formats.schema import Schema, Variable


class MySimAdapter(FormatAdapter):
    name = "MySim"            # what inspect, save and provenance call the format

    @classmethod
    def can_handle(cls, path):
        """Is this file yours? Check something inside it (a magic number, a
        group name, a header field), not the extension alone."""
        with open(path, "rb") as f:
            return f.read(4) == b"MSIM"

    def inspect(self, path):
        """Describe the file without reading its data."""
        ...
        return Schema(variables=(Variable("density"), Variable("temperature")),
                      grid=(nx, ny, nz))          # or rows=n for a point set

    def read(self, path, location):
        """One variable as a full numpy array. `location` is the variable's
        name, or the `location` you gave its Variable in inspect."""
        ...
```

- `read` returns the **whole** array; Sieve cuts it to the region and stride a
  spec asks for. A reader whose library can read part of an array overrides
  `read_part(path, location, request)` instead and sets
  `supports_strided_read = True`, so the cut happens on disk.
- A layout inside HDF5 can subclass `HDF5Adapter`: give each `Variable` its
  dataset path as `location` and reading is inherited, with hyperslab reads.
- `Schema` also takes `geometry=` (where the grid sits: `geometry.Uniform(origin,
  spacing)`) and `attributes=` (scalars the file states: a box size, a time,
  units). Give geometry only when the file states it.
- A scalar stored in the file goes in `attributes`, not `variables`.
- Import the reader library inside the methods, or at the top of the file; use
  an installed library. Never hand-parse a byte layout.

## Writing one yourself

```
sieve adapter new mysim               # writes mysim.py from a template
sieve adapter new mysim --base hdf5   # for a layout inside HDF5: reading is inherited
sieve adapter add mysim.py            # trust it
sieve adapter test /data/run1.h5      # inspect a file and check a small read
```

`add` puts the file's sha256 in Sieve's reader ledger and keeps a copy under
that hash; the copy is what runs. Editing `mysim.py` afterwards changes
nothing until you `add` it again, which trusts the new version in place of the
old. Your reader runs with your own trust, as any code you install does.

Your readers are asked before Sieve's own, each taking a file only when its
`can_handle` returns True. A check that accepts every HDF5 file replaces
Sieve's HDF5 reader for all of them. If your reader claims a file and then
fails on it, Sieve warns and reads the file with the next reader in line.

```
sieve adapter list               # trusted readers, in the order they are asked
sieve adapter which FILE         # which reader takes a file, and who else would
sieve adapter test FILE [--reader NAME]
sieve adapter remove mysim       # take it out of the ledger
```

## Naming the reader in a spec

A spec can say which reader to use instead of letting Sieve pick:

```python
source("/data/run1.h5", "MySim")                    # a trusted reader's name
source("/data/run1.h5", "/home/me/readers/mysim.py")   # or its file
source("/data/run1.h5", "hdf5")                     # or one of Sieve's own
```

A named reader is not asked whether it claims the file, so this is also how a
file its `can_handle` would refuse gets read. Naming a file does not trust it:
the file runs only if its hash is in the ledger. `inspect(path, reader=...)`
takes the same argument, so the schema you write a spec against comes from the
reader that will run it. Over a folder, the reader reads every timestep.

## Letting an agent write one (`NEEDS_ADAPTER`)

This section is written for the agent.

`inspect` returned `NEEDS_ADAPTER`: no reader recognizes the file. You write a
reader to the contract above, and `submit_adapter` checks it against the real
file. Only a reader that passes is trusted; from then on it serves every file
it claims, without your help.

1. **Identify the format** from the evidence in the handshake: name, extension,
   size, and a hex dump of the head and tail. Magic bytes and embedded strings
   usually settle it.
2. **Choose an installed library** that reads it, such as `netCDF4`, `h5py`,
   `zarr`, `pyarrow`, `scipy.io`, `astropy.io.fits`, `asdf`, `pygio` or `numpy`.
   If no library fits, stop and tell the scientist. Do not hand-parse bytes.
3. **Tell the scientist** what you found and that you are writing a reader for
   it, which will be kept for later files of this kind.
4. **Write the module**: one `FormatAdapter` subclass, as above. Pick a `name`
   no other reader has. Then call `submit_adapter(filepath, module_code)`.
5. **If it is rejected**, read the step that failed, fix the module, and submit
   again. Then repeat the original `inspect`.

### What the check verifies, and what it cannot

`submit_adapter` (and `sieve adapter test`, the same check) verifies that:

1. the file defines one `FormatAdapter` subclass with a `name` that is not one
   of Sieve's own, and fills in `can_handle`, `inspect` and `read`;
2. it claims the file it was written for;
3. `inspect` returns a `Schema` with variables and a `grid=` or `rows=`;
4. a narrowed read of the first variable returns numbers in exactly the shape
   asked for, matching the same cells cut from a wider read.

It cannot tell whether your metadata is **true**. That part is up to you:

- Read every value from the file. Never fill a gap with a plausible constant.
  If something required is missing, `raise ValueError` with a clear message.
- List the real data fields, not just the first one that happens to work.
- Headerless raw data is accepted only under a declared convention that can be
  checked, the way Sieve's `raw` reader takes the shape and type from the
  filename (`name_302x302x302_uint8.raw`) and refuses a file whose size does
  not match.

### Keep readers inert

A reader is ordinary Python that runs inside the Sieve server, and on a remote
host next to the data, with full access to the machine. It is not sandboxed
the way specs are. So a reader must only read:

- no network access, subprocesses or file writes;
- nothing outside the file it was given;
- no state kept at import time beyond constants.

### After it passes

Its hash goes in the ledger as a model-written reader. Those are asked after
Sieve's own readers, so a model-written reader never takes over a format Sieve
already reads, though a spec can name it. Submitting a reader with the same
name as an earlier model-written one replaces it; a name the scientist's own
reader has is refused.

## On a remote host

A remote run reads with the same readers a local one would. The caller copies
its trusted reader files to the host once, by hash, and the reducer there
trusts exactly those and refuses a file whose bytes do not match its hash.
Nothing needs installing on the remote side.

## Writers are never generated

A format read through your reader can be saved to any built-in format (HDF5,
VTK, `.npz`, and so on), but not back into its own format.
