"""NumPy .npz archives."""

import os

import numpy as np

from vislang.formats import geometry as geo
from vislang.formats.adapters.base import FormatAdapter, UnsupportedFormatError
from vislang.formats.schema import Schema, Variable


class NpzAdapter(FormatAdapter):
    """NumPy .npz archives: what save() writes when asked for .npz or when a
    source's own format has no writer, and a common way to pass arrays around.

    numpy is the trusted library here, and every fact comes from the archive's
    own member headers (shape, dtype) — nothing is inferred from values. What
    the archive holds is decided from those shapes:

      every data array >= 2-D with one shared shape  -> a grid of that shape
      every data array 1-D with one shared length    -> particles (rows)
      anything else                                  -> listed, no dimension

    In the last case region/subsample refuse, as they do for any source whose
    shape is unknown, rather than guess. 0-d and one-element members are
    attributes.

    Reserved `sieve_*` members are metadata, never variables: the provenance
    record, and the geometry save() writes beside a grid (sieve_origin +
    sieve_spacing, or sieve_points for a grid whose points are listed one by
    one), so a cut that is read back still knows where it sits."""

    name = "npz"
    supports_strided_read = False      # np.load reads a member whole
    supports_column_pushdown = True    # members are read one by one

    _ZIP_MAGIC = b'PK\x03\x04'

    @classmethod
    def can_handle(cls, filepath):
        if os.path.splitext(filepath)[1].lower() != '.npz':
            return False
        try:
            with open(filepath, 'rb') as f:
                return f.read(4) == cls._ZIP_MAGIC
        except OSError:
            return False

    @staticmethod
    def _headers(filepath):
        """{member: (shape, dtype)} from each .npy header, without reading data."""
        import zipfile
        from numpy.lib import format as npformat
        out = {}
        with zipfile.ZipFile(filepath) as zf:
            for entry in zf.namelist():
                if not entry.endswith('.npy'):
                    continue
                with zf.open(entry) as f:
                    version = npformat.read_magic(f)
                    read = (npformat.read_array_header_1_0 if version == (1, 0)
                            else npformat.read_array_header_2_0)
                    shape, _fortran, dtype = read(f)
                out[entry[:-len('.npy')]] = (tuple(int(n) for n in shape), dtype)
        return out

    def inspect(self, filepath):
        headers = self._headers(filepath)
        # A 0-d or one-element member is an attribute (a scalar, or a label
        # saved as np.array(["…"])), not a column.
        def _scalar(shape):
            return len(shape) == 0 or shape == (1,)
        data = {k: v for k, v in headers.items()
                if not k.startswith('sieve_') and not _scalar(v[0])}
        if not data:
            raise UnsupportedFormatError(
                f"{os.path.basename(filepath)} holds no data arrays")

        attributes = {}
        scalars = [k for k, v in headers.items()
                   if not k.startswith('sieve_') and _scalar(v[0])]
        if scalars:
            with np.load(filepath, allow_pickle=False) as z:
                for k in scalars:
                    value = z[k].reshape(-1)[0].item()
                    attributes[k] = value if isinstance(value, (int, float, str)) \
                        else str(value)

        shapes = {shape for shape, _ in data.values()}
        grid = rows = None
        if len(shapes) == 1:
            shape = next(iter(shapes))
            if len(shape) >= 2:
                grid = shape
            else:
                rows = shape[0]

        geometry = None
        if grid is not None:
            if 'sieve_points' in headers:
                geometry = geo.CurvilinearUnread()      # bulk: read with the data
            elif 'sieve_origin' in headers and 'sieve_spacing' in headers:
                with np.load(filepath, allow_pickle=False) as z:
                    geometry = geo.from_arrays(
                        {k: z[k] for k in ('sieve_origin', 'sieve_spacing',
                                           'sieve_in_cells') if k in z.files})

        variables = tuple(Variable(k, int(dt.itemsize)) for k, (_, dt) in data.items())
        return Schema(variables, grid=grid, rows=rows, geometry=geometry,
                      attributes=attributes)

    def read(self, filepath, location):
        with np.load(filepath, allow_pickle=False) as z:
            return z[str(location)]

    def read_geometry(self, filepath):
        """The listed-point positions save() stored beside a grid, uncut."""
        with np.load(filepath, allow_pickle=False) as z:
            if 'sieve_points' not in z.files:
                return None
            return geo.curvilinear(z['sieve_points'])
