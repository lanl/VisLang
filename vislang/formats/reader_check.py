"""The one check a reader passes: what `submit_adapter` requires before a
model-written reader is trusted, and what `sieve adapter test` runs on request.

A reader is a `.py` file defining one FormatAdapter subclass (adapters/base.py).
`module_class` imports such a file and returns that class; `check` runs it
against a real data file:

    1. it claims the file (`can_handle`), when the caller asks for that;
    2. `inspect` returns a Schema that lists variables and says whether they
       are a grid or rows, and so where they sit;
    3. a narrowed read of the first variable returns exactly the cells it asked
       for, and those match the same cells cut from a wider read.

The check is hand-written and never generated. It is the trust step for code
the model wrote: nothing the model says about its reader is taken on faith.
`gather_evidence` is the other half of that handshake: the format clues the
model is shown when no reader takes a file.
"""

import importlib.util
import os
import sys

import numpy as np

from vislang.formats.adapters.base import FormatAdapter
from vislang.formats.schema import GridRequest, RowsRequest, Schema

HEADER_BYTES = 1024
TAIL_BYTES = 256


# ---------------------------------------------------------------------------
# A reader file -> its class
# ---------------------------------------------------------------------------
def _overrides(cls, attr):
    """True if `cls` replaces FormatAdapter's own `attr`."""
    mine = getattr(cls, attr, None)
    base = getattr(FormatAdapter, attr)
    return getattr(mine, "__func__", mine) is not getattr(base, "__func__", base)


def _import(path, modname):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod            # dataclasses & co. look themselves up here
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(modname, None)
        raise
    return mod


def module_class(path, modname):
    """Import the reader file `path` as `modname` and return the one
    FormatAdapter subclass it defines. Raises ValueError saying what is
    missing. Importing runs the file's code: call it only on a file that is
    trusted, or that is about to be checked."""
    try:
        mod = _import(path, modname)
    except Exception as e:
        raise ValueError(f"could not import: {type(e).__name__}: {e}") from e
    classes = [obj for obj in vars(mod).values()
               if isinstance(obj, type) and issubclass(obj, FormatAdapter)
               and obj.__module__ == mod.__name__]
    if not classes:
        raise ValueError("defines no FormatAdapter subclass")
    if len(classes) > 1:
        raise ValueError(f"defines {len(classes)} FormatAdapter subclasses "
                         f"({', '.join(c.__name__ for c in classes)}); a reader "
                         f"file holds one")
    cls = classes[0]
    missing = [m for m in ("can_handle", "inspect") if not _overrides(cls, m)]
    if not (_overrides(cls, "read") or _overrides(cls, "read_part")
            or _overrides(cls, "read_parts")):
        missing.append("read")
    if missing:
        raise ValueError(f"{cls.__name__} does not fill in {', '.join(missing)}()")
    if not isinstance(cls.name, str) or not cls.name.strip():
        raise ValueError(f"{cls.__name__} has no `name`")
    return cls


def strip_fences(code):
    """`code` without a surrounding ``` fence, as a model often sends it."""
    code = code.strip()
    if code.startswith("```"):
        lines = code.splitlines()[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        code = "\n".join(lines)
    return code


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------
def as_schema(result):
    """A reader's inspect() result, checked to be a Schema."""
    if not isinstance(result, Schema):
        raise TypeError(f"inspect() returned {type(result).__name__}, not a Schema "
                        f"(see the template: sieve adapter new)")
    return result


def _corner(schema, variable, n):
    """(a ReadRequest of `variable` for the first `n` cells per axis or rows,
    the shape it keeps)."""
    variables = {variable.name: variable.where}
    if schema.grid is not None:
        stops = tuple(min(n, int(s)) for s in schema.grid)
        return GridRequest(variables, tuple(slice(0, s) for s in stops)), stops
    k = min(n, int(schema.rows))
    return RowsRequest(variables, slice(0, k), int(schema.rows)), (k,)


def _same(a, b):
    if a.shape != b.shape or a.dtype != b.dtype:
        return False
    return bool(np.array_equal(a, b, equal_nan=a.dtype.kind in "fc"))


def check(adapter, path, claim=True):
    """Run `adapter` (a reader instance) on the data file `path`. Returns
    [(ok, message)], one per step, ending at the first that fails."""
    steps = []
    name = adapter.name
    if claim:
        try:
            ok = bool(adapter.can_handle(path))
        except Exception as e:
            return [(False, f"can_handle raised {type(e).__name__}: {e}")]
        if not ok:
            return [(False, f"{name!r} does not claim {os.path.basename(path)} "
                            f"(can_handle returned False)")]
        steps.append((True, f"claims {os.path.basename(path)}"))

    try:
        schema = as_schema(adapter.inspect(path))
    except Exception as e:
        return steps + [(False, f"inspect failed: {type(e).__name__}: {e}")]
    if not schema.variables:
        return steps + [(False, "inspect listed no variables")]
    if schema.grid is None and not schema.rows:
        return steps + [(False, "inspect gave neither grid= (a grid's shape) nor "
                                "rows= (a point set's length), so Sieve cannot "
                                "tell where the values sit")]
    shape = (f"grid {tuple(schema.grid)}" if schema.grid is not None
             else f"{schema.rows} rows")
    steps.append((True, f"inspect: {len(schema.variables)} variable(s) "
                        f"{schema.names[:6]}, {shape}"))

    first = schema.variables[0]
    var = first.name
    small, stops = _corner(schema, first, 4)
    wide, wide_stops = _corner(schema, first, 8)
    try:
        a = np.asarray(adapter.read_parts(path, small)[var])
        b = np.asarray(adapter.read_parts(path, wide)[var])
    except Exception as e:
        return steps + [(False, f"reading {var!r} failed: {type(e).__name__}: {e}")]
    if a.size == 0:
        return steps + [(False, f"reading {var!r} returned no values")]
    if a.dtype.kind not in "biufc":
        return steps + [(False, f"reading {var!r} returned {a.dtype} values, not "
                                f"numbers")]
    if a.shape != stops or b.shape != wide_stops:
        got = a.shape if a.shape != stops else b.shape
        want = stops if a.shape != stops else wide_stops
        return steps + [(False, f"reading the first {want} of {var!r} returned shape "
                                f"{got}; does inspect state the shape the data "
                                f"has, and does read() return the whole array?")]
    if not _same(a, b[tuple(slice(0, s) for s in stops)]):
        return steps + [(False, f"a narrowed read of {var!r} does not match the "
                                f"same cells cut from a wider read")]
    steps.append((True, f"read {var!r}: corner {stops}, dtype {a.dtype}; a narrowed "
                        f"read matches a wider read cut down"))
    return steps


# ---------------------------------------------------------------------------
# Evidence shown to the session model when no reader takes a file
# ---------------------------------------------------------------------------
def gather_evidence(filepath):
    """A text block of format clues for the session model: filename, extension,
    size, and a hex dump of the head (and tail, for large files). Metadata only —
    no bulk read. Surfaced by adapters.get_adapter through NeedsAdapterError."""
    size = os.path.getsize(filepath)
    with open(filepath, "rb") as f:
        head = f.read(HEADER_BYTES)
        if size > HEADER_BYTES + TAIL_BYTES:
            f.seek(-TAIL_BYTES, os.SEEK_END)
            tail = f.read(TAIL_BYTES)
        else:
            tail = b""

    def hexdump(data, base=0):
        lines = []
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            hexpart = " ".join(f"{b:02x}" for b in chunk)
            asciipart = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            lines.append(f"{base + i:08x}  {hexpart:<47}  |{asciipart}|")
        return "\n".join(lines)

    parts = [
        f"Filename: {os.path.basename(filepath)}",
        f"Extension: {os.path.splitext(filepath)[1] or '(none)'}",
        f"File size: {size} bytes",
        "",
        f"Hex dump of first {len(head)} bytes:",
        hexdump(head),
    ]
    if tail:
        parts += ["", f"Hex dump of last {len(tail)} bytes:",
                  hexdump(tail, base=size - len(tail))]
    return "\n".join(parts)
