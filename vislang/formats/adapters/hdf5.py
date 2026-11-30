"""HDF5, through h5py (and semantic bindings, schema_binding.py)."""

import os

from vislang.formats.adapters.base import FormatAdapter
from vislang.formats.schema import GridRequest, Schema, Variable


class HDF5Adapter(FormatAdapter):
    name = "HDF5"
    supports_strided_read = True      # 3-D hyperslab pushdown in read_part
    supports_column_pushdown = True   # reads only the requested datasets

    _EXTENSIONS = ('.h5', '.hdf5', '.hdf')
    _MAGIC = b'\x89HDF\r\n\x1a\n'

    @classmethod
    def can_handle(cls, filepath):
        ext = os.path.splitext(filepath)[1].lower()
        if ext in cls._EXTENSIONS:
            return True
        try:
            with open(filepath, 'rb') as f:
                return f.read(8) == cls._MAGIC
        except OSError:
            return False

    def inspect(self, filepath):
        # The container is known (h5py reads any HDF5), but the semantics are
        # not. Try the binding path — it reuses a FROZEN, verified binding for
        # this schema. Fall back to a flat generic listing if none is cached; a
        # new binding is created only via the submit_binding handshake (the
        # session model proposes, verify_binding validates).
        #   VISLANG_NO_BINDING=1  -> always the generic listing (ignore bindings)
        # (bind_hdf5 is frozen-or-None regardless; the remote reducer relies on
        # that to stay model-free yet name-consistent with the local planner.)
        if os.environ.get("VISLANG_NO_BINDING"):
            return self._generic_inspect(filepath)
        try:
            from vislang.formats import schema_binding
            bound = schema_binding.bind_hdf5(filepath)
            if bound is not None:
                return bound
        except Exception as e:
            # A real error in the binding path — don't mask it silently.
            import sys
            print(f"[VisLang] binding path failed for {filepath}: "
                  f"{type(e).__name__}: {e}; falling back to generic HDF5 inspection.",
                  file=sys.stderr)
        return self._generic_inspect(filepath)

    def _generic_inspect(self, filepath):
        import h5py

        variables = []
        attributes = {}
        dataset_shapes = {}

        with h5py.File(filepath, 'r') as f:
            # netCDF-4 is HDF5 underneath, and netcdf-c materializes every
            # DIMENSION a file declares as a dataset of its own. Listing those
            # as variables would invent fields nobody stored — so skip them, but
            # only in a file that says it is netCDF (the _NCProperties stamp
            # netcdf-c writes). A hand-built HDF5 that uses dimension scales for
            # real data is untouched.
            is_netcdf4 = '_NCProperties' in f.attrs

            def collect_datasets(name, obj):
                if isinstance(obj, h5py.Dataset):
                    if is_netcdf4 and obj.attrs.get('CLASS') == b'DIMENSION_SCALE':
                        return
                    variables.append(Variable(name, obj.dtype.itemsize))
                    dataset_shapes[name] = obj.shape

            f.visititems(collect_datasets)
            for key in f.attrs:
                if key == "sieve_provenance":
                    # The record links to its parent by data_sha256 (read via
                    # provenance.record_for), so it never needs to ride along
                    # as a source attribute — where a whole record would bloat
                    # the schema the remote catalog stores.
                    continue
                val = f.attrs[key]
                attributes[key] = val.item() if hasattr(val, 'item') else val

        for var, shape in dataset_shapes.items():
            attributes[f"{var}_shape"] = shape

        # Modality from the dataset shapes (no bulk read):
        #  - all 1-D of one length -> rows (a point set or table);
        #  - N-D (>=3) datasets sharing one shape -> a grid of that shape.
        # This keeps the generic listing usable for region/subsample even with
        # no LLM binding (e.g. the remote reducer on a cache miss).
        grid = rows = None
        if dataset_shapes:
            all_1d = all(len(s) == 1 for s in dataset_shapes.values())
            nd_shapes = {s for s in dataset_shapes.values() if len(s) >= 3}
            if all_1d:
                lengths = set(s[0] for s in dataset_shapes.values())
                if len(lengths) == 1:
                    rows = lengths.pop()
            elif len(nd_shapes) == 1:
                grid = nd_shapes.pop()

        return Schema(tuple(variables), grid=grid, rows=rows, attributes=attributes)

    def read_part(self, filepath, location, request):
        # `location` is either a dataset-path string (generic inspect, where the
        # variable name IS the path) or a binding token dict from
        # schema_binding: {"source", "component"}.
        import h5py

        if isinstance(location, dict):
            source = location["source"]
            comp = location.get("component")
        else:
            source, comp = location, None

        with h5py.File(filepath, 'r') as f:
            dset = f[source]
            if comp is not None:
                # 2-D (N, k) -> one column via hyperslab (only that column is
                # read), then its rows.
                return request.cut(dset[:, comp])
            match request:
                case GridRequest(box=box) if dset.ndim == len(box):
                    return dset[box]               # hyperslab: only the box is read
                case _:
                    return request.cut(dset[:])
