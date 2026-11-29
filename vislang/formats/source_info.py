"""SourceInfo: what the pipeline knows about one source before reading it."""

from dataclasses import dataclass, field

from vislang.formats import geometry as geo


@dataclass
class SourceInfo:
    """What the pipeline knows about one source before reading it: the
    reader's Schema of it, flattened, plus the coordinate variables inspect
    resolved. Reading it produces a Cut (interpreter/cut.py)."""
    filepath: str
    filetype: str                      # the reader's name: reads route back to it
    variables: list
    grid: tuple | None = None          # cells per axis, for a grid
    rows: int | None = None            # rows of a point set or table
    # Which variables are the spatial coordinates of a point set, as
    # (x, y, z); None for a grid, whose coordinates are its indices.
    positions: tuple | None = None
    # Where the grid sits (geometry.py), or None when the source does not say.
    # A curvilinear grid's points are bulk data: inspect reports
    # CurvilinearUnread, and they are read when a region needs them.
    geometry: object = None
    attributes: dict = field(default_factory=dict)
    # Bytes per value, by variable, from the header; the cost estimator
    # assumes 4 where one is missing.
    itemsizes: dict = field(default_factory=dict)
    # How the reader finds a variable, where that is not simply its name
    # (an HDF5 dataset path, a FITS HDU and column).
    locations: dict = field(default_factory=dict)
    # False only for a stand-in built from a catalog schema that predates
    # geometry: there `geometry = None` means "not reported", not "index
    # space", so a region's coordinates cannot be decided from it.
    geometry_known: bool = True
    # A remote HDF5's schema tree, kept for the binding offer (no copy needed).
    schema_tree: dict | None = None

    @classmethod
    def from_schema(cls, filepath, filetype, schema):
        """The SourceInfo for a reader's Schema of `filepath`."""
        return cls(filepath, filetype, schema.names,
                   grid=tuple(schema.grid) if schema.grid is not None else None,
                   rows=schema.rows, geometry=schema.geometry,
                   attributes=dict(schema.attributes),
                   itemsizes={v.name: v.itemsize for v in schema.variables
                              if v.itemsize is not None},
                   locations={v.name: v.location for v in schema.variables
                              if v.location is not None})

    @classmethod
    def from_wire(cls, uri, schema):
        """The SourceInfo for a schema dict as a remote inspect reports it (and
        the catalog stores it). Its `dimensions` key is the wire's shape."""
        schema = schema or {}
        dims = schema.get("dimensions") or {}
        return cls(uri, schema.get("filetype", "remote"), list(schema.get("variables") or []),
                   grid=tuple(dims["grid"]) if dims.get("grid") is not None else None,
                   rows=dims.get("particles"),
                   positions=tuple(schema["positions"]) if schema.get("positions") else None,
                   geometry=geo.from_descriptor(schema.get("geometry")),
                   attributes=dict(schema.get("attributes") or {}),
                   itemsizes=dict(schema.get("itemsizes") or {}),
                   # A schema stored before geometry was reported says nothing
                   # either way — not "index space".
                   geometry_known="geometry" in schema)

    @property
    def is_point_set(self):
        """True for points or table rows; False for a grid. Decides how a
        region, a subsample and a threshold apply."""
        return bool(self.positions) or self.rows is not None

    def wire_dimensions(self):
        """{'grid': shape, 'particles': rows}, the wire's form of grid and rows."""
        dims = {}
        if self.grid is not None:
            dims["grid"] = tuple(self.grid)
        if self.rows is not None:
            dims["particles"] = self.rows
        return dims

    def _region_coords_text(self):
        """What a region()'s numbers mean on this data — the line an author
        needs to write one in the coordinates ParaView will show."""
        grid = self.grid
        if self.positions or self.rows is not None:
            return "world (the position variables)"
        if not grid:
            return None
        match self.geometry:
            case None if not self.geometry_known:
                return None
            case None:
                return ("cells — the file does not say where the grid sits, so "
                        "its world coordinates are its indices")
            case geo.Uniform(o, s, in_cells=True):
                return (f"cells, numbered as in its source — this is a cut placed "
                        f"among its source's cells (origin {o}, every {s}); the "
                        f"source states no geometry")
            case geo.Uniform(o, s):
                spans = ", ".join(
                    f"{'xyz'[a]} {min(o[a], o[a] + (n - 1) * s[a]):g} to "
                    f"{max(o[a], o[a] + (n - 1) * s[a]):g}"
                    for a, n in enumerate(grid[:len(o)]))
                return (f"world — origin {o}, spacing {s}; spans "
                        f"{spans} (coords='cells' for indices)")
        return ("world — each grid point's position is listed (curvilinear); "
                "a box selects the smallest block of cells holding it "
                "(coords='cells' for indices)")

    def __str__(self):
        output = [f"File: {self.filepath}", f"Type: {self.filetype}",
                  f"\nAvailable Variables ({len(self.variables)}):"]
        output += [f"  - {var}" for var in self.variables]
        dims = self.wire_dimensions()
        if dims:
            output.append("\nDimensions:")
            output += [f"  - {dim}: {size}" for dim, size in dims.items()]
        if self.positions:
            output.append(f"\nCoordinates: {self.positions}")
        region_line = self._region_coords_text()
        if region_line:
            output.append(f"\nregion() coordinates: {region_line}")
        if self.attributes:
            output.append("\nAttributes:")
            output += [f"  - {attr}: {value}" for attr, value in self.attributes.items()]
        return "\n".join(output)

