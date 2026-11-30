"""The reader interface: everything that passes between a reader and Sieve.

A reader's `inspect(path)` returns a `Schema` — what the file holds, from its
header alone. Its `read_parts(path, request)` is handed a `ReadRequest` —
which variables the spec needs, and which part of them: a `GridRequest` (a box
of cells) or a `RowsRequest` (rows of a point set). Nothing else crosses: a
reader never sees a spec, a plan, or the post-read cuts (thresholds,
coarsening), and Sieve never sees a reader's library.
"""

from dataclasses import dataclass, field
from typing import Any, Mapping

import numpy as np


@dataclass(frozen=True)
class Variable:
    """One array in the file."""
    name: str
    itemsize: int | None = None   # bytes per value, when the header states it
    location: Any = None          # how the reader finds it; None means by its name

    @property
    def where(self):
        return self.name if self.location is None else self.location


@dataclass(frozen=True)
class Schema:
    """What a file holds, read from its header.

    `grid` is the shape of the file's grid, `rows` the length of its point or
    table columns. Most files have one or the other; a few have both (a yt
    dataset with particles in a mesh, a FITS file with an image and a table).
    `geometry` is where the grid sits (geometry.py), or None when the file
    does not say."""
    variables: tuple[Variable, ...]
    grid: tuple[int, ...] | None = None
    rows: int | None = None
    geometry: object = None
    attributes: Mapping[str, Any] = field(default_factory=dict)

    @property
    def names(self):
        return [v.name for v in self.variables]


EVERY_CELL = (slice(None),) * 3


@dataclass(frozen=True)
class GridRequest:
    """`variables` of a grid, each cut to `box`: one slice per axis, holding
    both the crop and the stride.

    `variables` maps each name to where it sits in the file (its
    `Variable.where`). A reader that can read part of an array indexes the
    file with the box directly (`dataset[request.box]`); one that cannot reads
    the whole array and returns `request.cut(array)`. Both give the same
    values."""
    variables: Mapping[str, Any]
    box: tuple[slice, ...] = EVERY_CELL

    def cut(self, array):
        """`array` cut to the box; an array of another rank is not the grid's."""
        array = np.asarray(array)
        return array[self.box] if array.ndim == len(self.box) else array


@dataclass(frozen=True)
class RowsRequest:
    """`variables` of a point set or table, each cut to `rows`: a slice, or an
    array of row numbers, into the `row_count` rows the source holds; None is
    every row. `variables` is as for GridRequest."""
    variables: Mapping[str, Any]
    rows: slice | np.ndarray | None = None
    row_count: int = 0

    def cut(self, array):
        """`array` cut to the rows; an array of another length is not a column."""
        array = np.asarray(array)
        if self.rows is not None and array.ndim in (1, 2) and len(array) == self.row_count:
            return array[self.rows]
        return array


ReadRequest = GridRequest | RowsRequest
