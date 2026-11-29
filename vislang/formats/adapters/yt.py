"""yt: the near-universal simulation reader (auto-detects across frontends)."""

import numpy as np

from vislang.formats import geometry as geo
from vislang.formats.adapters.base import FormatAdapter
from vislang.formats.schema import Schema, Variable


class YTAdapter(FormatAdapter):
    """Simulation data in any format yt recognizes: yt.load() sniffs the file
    against its frontends (Enzo, FLASH, Gadget, RAMSES, AREPO, Athena, ...).
    Asked first, so a simulation file is read with its proper fields; the
    magic-byte readers take what yt does not claim.
    """

    name = "yt"

    def __init__(self):
        # (ds, field_lookup, covering) per (filepath, want_grid), so reading
        # several variables doesn't re-run yt.load() for each.
        self._ctx_cache = {}

    @staticmethod
    def _quiet_yt():
        import yt
        try:
            yt.set_log_level("error")
        except Exception:
            pass
        return yt

    def _ctx(self, filepath, want_grid):
        key = (filepath, want_grid)
        if key not in self._ctx_cache:
            yt = self._quiet_yt()
            ds = yt.load(filepath)
            field_lookup = {}
            for ftype, fname in ds.field_list:
                field_lookup.setdefault(str(fname), (ftype, fname))
            covering = None
            if want_grid:
                try:
                    covering = ds.covering_grid(level=0,
                                                left_edge=ds.domain_left_edge,
                                                dims=ds.domain_dimensions)
                except Exception:
                    covering = None
            self._ctx_cache[key] = (ds, field_lookup, covering)
        return self._ctx_cache[key]

    @classmethod
    def can_handle(cls, filepath):
        try:
            yt = cls._quiet_yt()
        except ImportError:
            return False
        try:
            yt.load(filepath)  # cheap: reads metadata, raises if unrecognized
            return True
        except Exception:
            return False

    def inspect(self, filepath):
        yt = self._quiet_yt()
        ds = yt.load(filepath)

        # field_list entries are (ftype, fname) tuples
        names = list(dict.fromkeys(str(fname) for _ftype, fname in ds.field_list))

        grid = rows = None
        attributes = {"yt_dataset_class": type(ds).__name__}

        try:
            dims = [int(d) for d in ds.domain_dimensions]
            attributes['domain_dimensions'] = dims
            if any(d > 1 for d in dims):
                grid = tuple(dims)
        except Exception:
            pass
        try:
            attributes['domain_left_edge'] = [float(x) for x in ds.domain_left_edge]
            attributes['domain_right_edge'] = [float(x) for x in ds.domain_right_edge]
        except Exception:
            pass
        try:
            counts = dict(ds.particle_type_counts)
            if counts:
                rows = int(sum(counts.values()))
                attributes['particle_type_counts'] = {k: int(v) for k, v in counts.items()}
        except Exception:
            pass
        try:
            attributes['current_time'] = float(ds.current_time)
        except Exception:
            pass

        # yt states the domain box and its cell counts, which is exactly a
        # uniform geometry. Absent either, geometry stays None (index space).
        geometry = None
        if grid is not None:
            geometry = geo.from_edges(attributes.get('domain_left_edge'),
                                      attributes.get('domain_right_edge'),
                                      attributes.get('domain_dimensions'))
        # The location says whether to read a covering grid or all_data.
        variables = tuple(Variable(v, location={"field": v, "grid": grid is not None})
                          for v in names)
        return Schema(variables, grid=grid, rows=rows, geometry=geometry,
                      attributes=attributes)

    def read(self, filepath, location):
        if isinstance(location, dict):
            field_name = location.get("field")
            want_grid = location.get("grid", False)
        else:
            field_name, want_grid = location, False

        ds, field_lookup, covering = self._ctx(filepath, want_grid)
        field = field_lookup.get(field_name, field_name)

        arr = None
        if covering is not None:
            try:
                arr = np.asarray(covering[field])   # 3-D grid field
            except Exception:
                arr = None
        if arr is None:
            arr = np.asarray(ds.all_data()[field])  # particle / fallback field
        return arr
