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
        os.environ['GENERICIO_NO_MPI'] = 'true'
        import pygio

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
        # Header-only metadata — NO bulk read. The previous implementation read
        # every variable's full array (~743s on an 8.9 GB HACC file) just to list
        # names and compute per-variable min/max; those min/max attributes were
        # unused, so we drop them and read only the header.
        os.environ['GENERICIO_NO_MPI'] = 'true'
        import pygio

        def _hdr(fn, path, default=None):
            try:
                return fn(path)
            except Exception:
                return default

        # Names/phys metadata are identical across partitions, so the #0 fallback
        # is safe for them (mirrors _read's partition handling).
        names = _hdr(pygio.read_variable_names, filepath)
        if not names:
            names = _hdr(pygio.read_variable_names, f"{filepath}#0", default=[])
        # Total particle count must come from the base path — a #0 partition
        # reports only its own rows. read_num_elems is reliable where
        # read_total_num_elems returns -1.
        n = _hdr(pygio.read_num_elems, filepath)
        rows = n if isinstance(n, int) and n >= 0 else None

        # Box size, needed to write this format back out (my_save). Same #0
        # fallback as the names above. NB phys_ORIGIN is deliberately not
        # captured: pygio.read_phys_origin returns the phys_scale (verified — two
        # files written with different origins read back the same origin, equal to
        # their scale), so capturing it would record the box size as the corner.
        attributes = {}
        scale = _hdr(pygio.read_phys_scale, filepath)
        if scale is None:
            scale = _hdr(pygio.read_phys_scale, f"{filepath}#0")
        if scale is not None:
            attributes['phys_scale'] = scale

        # Exact per-variable dtypes, from the same header. Two uses: honest byte
        # math in the estimator (itemsizes), and deciding BEFORE a read whether a
        # result can be written back as GenericIO (dtype names survive the remote
        # schema's JSON hop, np.dtype objects would not).
        dtypes = _hdr(pygio.read_variable_dtypes, filepath)
        if not dtypes:
            dtypes = _hdr(pygio.read_variable_dtypes, f"{filepath}#0", default={})
        dtypes = {k: np.dtype(v) for k, v in (dtypes or {}).items()}
        if dtypes:
            attributes['dtypes'] = {k: dt.name for k, dt in dtypes.items()}
        variables = tuple(Variable(name, dtypes[name].itemsize if name in dtypes else None)
                          for name in names or [])
        return Schema(variables, rows=rows, attributes=attributes)

    def read(self, filepath, location):
        return self._read(filepath, variables=[location])[location]

    def read_parts(self, filepath, locations, request):
        # One file read for every requested column (pygio has no row-level
        # partial read, so the rows are cut in memory).
        raw = self._read(filepath, variables=list(dict.fromkeys(locations.values())))
        return {var: request.cut(raw[loc]) for var, loc in locations.items()}
