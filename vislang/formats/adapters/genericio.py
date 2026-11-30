"""GenericIO (HACC), through pygio."""

import os

import numpy as np

from vislang.formats.adapters.base import FormatAdapter
from vislang.formats.schema import Schema, Variable


class GenericIOAdapter(FormatAdapter):
    name = "GenericIO"
    supports_column_pushdown = True   # pygio reads only requested variables
    # supports_strided_read stays False: pygio has no row-level partial read —
    # subsample happens in memory after the column read.

    @classmethod
    def can_handle(cls, filepath):
        # GenericIO files carry a "HACC" magic in their header.
        try:
            with open(filepath, 'rb') as f:
                head = f.read(64)
            return b'HACC' in head
        except OSError:
            return False

    @staticmethod
    def _read(filepath, variables=None):
        pygio = _pygio()

        def _do(path):
            if variables is not None:
                try:  # column pushdown: read only requested variables
                    return pygio.read_genericio(path, variables=list(variables))
                except TypeError:  # older pygio without a variables= kwarg
                    return pygio.read_genericio(path)
            return pygio.read_genericio(path)

        try:
            return _do(filepath)
        except Exception:
            # Partitioned files use the #0 notation
            return _do(f"{filepath}#0")

    def inspect(self, filepath):
        # The header only: no bulk read.
        pygio = _pygio()
        names = _header(pygio.read_variable_names, filepath) or []
        # Total particle count must come from the base path — a #0 partition
        # reports only its own rows. read_num_elems is reliable where
        # read_total_num_elems returns -1.
        try:
            n = pygio.read_num_elems(filepath)
        except Exception:
            n = None
        rows = n if isinstance(n, int) and n >= 0 else None

        # Box size, needed to write this format back out (save._write_genericio).
        # NB phys_ORIGIN is deliberately not
        # captured: pygio.read_phys_origin returns the phys_scale (verified — two
        # files written with different origins read back the same origin, equal to
        # their scale), so capturing it would record the box size as the corner.
        attributes = {}
        scale = _header(pygio.read_phys_scale, filepath)
        if scale is not None:
            attributes['phys_scale'] = scale

        # Exact per-variable dtypes, from the same header. Two uses: honest byte
        # math in the estimator (itemsizes), and deciding BEFORE a read whether a
        # result can be written back as GenericIO (dtype names survive the remote
        # schema's JSON hop, np.dtype objects would not).
        dtypes = _header(pygio.read_variable_dtypes, filepath) or {}
        dtypes = {k: np.dtype(v) for k, v in dtypes.items()}
        if dtypes:
            attributes['dtypes'] = {k: dt.name for k, dt in dtypes.items()}
        variables = tuple(Variable(name, dtypes[name].itemsize if name in dtypes else None)
                          for name in names)
        return Schema(variables, rows=rows, attributes=attributes)

    def read(self, filepath, location):
        return self._read(filepath, variables=[location])[location]

    def read_parts(self, filepath, request):
        # One file read for every requested column (pygio has no row-level
        # partial read, so the rows are cut in memory).
        locations = request.variables
        raw = self._read(filepath, variables=list(dict.fromkeys(locations.values())))
        return {var: request.cut(raw[loc]) for var, loc in locations.items()}


def _pygio():
    """pygio, without MPI (Sieve reads one process's worth of a file)."""
    os.environ['GENERICIO_NO_MPI'] = 'true'
    import pygio
    return pygio


def _header(read, filepath):
    """`read(path)` of a header field, from the file or — for a partitioned
    file, whose base path may say nothing — its first partition (`#0`).
    Names, box size and dtypes are the same in every partition. None when
    neither says."""
    for path in (filepath, f"{filepath}#0"):
        try:
            value = read(path)
        except Exception:
            continue
        if value is not None and not (isinstance(value, (list, tuple, dict)) and not value):
            return value
    return None
