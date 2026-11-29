"""Headerless raw volumes, named <name>_<nx>x<ny>x<nz>_<dtype>.raw."""

import os
import re

import numpy as np

from vislang.formats.adapters.base import FormatAdapter
from vislang.formats.schema import Schema, Variable


class RawAdapter(FormatAdapter):
    """A headerless volume whose name states its shape and type, the convention
    of the Open SciVis Datasets: `<name>_<nx>x<ny>x<nz>_<dtype>.raw`, x varying
    fastest (array[z][y][x] in C), little-endian.

    The bytes carry nothing to check against, so the declaration is checked
    against the file instead: the size must be exactly nx·ny·nz·itemsize, or
    the file is not claimed. It is the one sanctioned raw-bytes reader (the
    trust ladder's last rung), not a parser of an unknown layout.

    The file is memory-mapped, never loaded: a box or stride reads only the
    pages it touches, so a volume larger than memory can still be cut.
    """

    name = "raw"
    supports_strided_read = True      # memmap slicing reads only what it touches
    supports_column_pushdown = True   # one variable per file
    slab_axis = 2                     # x fastest: z planes are the contiguous slabs
    fast_axis = 0                     # an x row is contiguous: a memmap reads it whole

    _NAME = re.compile(r'^(?P<var>.+?)_(?P<nx>\d+)x(?P<ny>\d+)x(?P<nz>\d+)_(?P<dtype>[a-z]+\d*)\.raw$')

    @classmethod
    def _declared(cls, filepath):
        """(var, shape, dtype) the name declares, checked against the file.
        Raises when the name parses but the type or the size disagrees."""
        base = os.path.basename(filepath)
        m = cls._NAME.match(base)
        if m is None:
            raise ValueError(f"{base!r} does not follow <name>_<nx>x<ny>x<nz>_<dtype>.raw")
        try:
            dtype = np.dtype(m["dtype"]).newbyteorder('<')
        except TypeError:
            dtype = None
        if dtype is None or dtype.kind not in "uif":
            raise ValueError(f"{base!r}: {m['dtype']!r} is not an integer or float type")
        shape = (int(m["nx"]), int(m["ny"]), int(m["nz"]))
        want = int(np.prod(shape)) * dtype.itemsize
        size = os.path.getsize(filepath)
        if size != want:
            raise ValueError(
                f"{base!r} declares {shape[0]}x{shape[1]}x{shape[2]} {dtype.name} = "
                f"{want:,} bytes, but the file is {size:,} bytes — not read")
        # In a series the name carries the timestep (`p#12_…raw`); the field
        # is the same in every file, so the label is not part of its name.
        var = re.sub(r"#\d+$", "", m["var"]) or m["var"]
        return var, shape, dtype

    @classmethod
    def can_handle(cls, filepath):
        """Any .raw named by the convention; inspect then checks the size."""
        return cls._NAME.match(os.path.basename(filepath)) is not None

    def inspect(self, filepath):
        var, shape, dtype = self._declared(filepath)
        attributes = {"dtype": dtype.name, "byte_order": "little-endian",
                      "layout": "x fastest (array[z][y][x] in C)",
                      f"{var}_shape": shape}
        return Schema((Variable(var, dtype.itemsize),), grid=shape, attributes=attributes)

    def read_part(self, filepath, location, request):
        _, shape, dtype = self._declared(filepath)
        mm = np.memmap(filepath, dtype=dtype, mode='r', shape=shape, order='F')
        return np.array(mm[request.box])
