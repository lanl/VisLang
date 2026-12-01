"""The Narrowing: everything a spec's narrowing forms ask of one source.

The planner fuses a spec's forms into one Narrowing, in two layers:

  Cut while reading — knowable from the schema, so folded into the read:
      grid_ranges   a crop and stride per grid axis   (region, subsample)
      rows          which rows of a point set          (subsample)
      project       which variables                    (fields)
  A reader sees these, as the ReadRequest `read_request()` builds.

  Cut after reading — `post_ops`, which need the values, applied in the order
  the spec wrote them:
      RowFilter     drop rows outside a box or failing a threshold
      RowSample     a subsample written after one of those (it samples what
                    is left, so it cannot be moved into the read)
      CellMask      a threshold on a grid: failing cells become NaN
      Coarsen       one value per block of cells

`apply_post_ops` runs the second layer on arrays, and `validate_narrowing`
checks a Narrowing against a schema before anything is read.
"""

import os
import warnings
from collections import Counter
from dataclasses import dataclass

import numpy as np

from vislang.formats.schema import EVERY_CELL, GridRequest, RowsRequest


# ---------------------------------------------------------------------------
# What is cut while reading
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class AxisRange:
    """One grid axis as cells [start:stop:step]; None start or stop is open.

    region(x=(0, 50)) then subsample(2) on a 3-D grid becomes
    [AxisRange(0, 50, 2), AxisRange(None, None, 2), AxisRange(None, None, 2)]."""
    start: int = None
    stop: int = None
    step: int = 1

    def to_slice(self):
        return slice(self.start, self.stop, self.step or 1)


# ---------------------------------------------------------------------------
# What is cut after reading
# ---------------------------------------------------------------------------
_COMPARE = {"<": np.less, "<=": np.less_equal, ">": np.greater,
            ">=": np.greater_equal, "==": np.equal, "!=": np.not_equal}


@dataclass(frozen=True)
class Predicate:
    """A threshold: keep where `var` `op` `value`."""
    var: str
    op: str
    value: float

    def holds(self, values):
        return _COMPARE[self.op](np.asarray(values), self.value)


@dataclass(frozen=True)
class BBox:
    """A box on a point set's coordinate values, (x, y, z) bounds; None is open."""
    lo: tuple = (None, None, None)
    hi: tuple = (None, None, None)


@dataclass(frozen=True)
class RowFilter:
    """Drop the rows outside `bbox` or failing any of `predicates`."""
    bbox: BBox = None
    predicates: tuple = ()


@dataclass(frozen=True)
class RowSample:
    """A subsample of the rows left after an earlier filter: every `factor`-th
    row for an int, a random fraction of them for a float in (0, 1]."""
    factor: object = 1


@dataclass(frozen=True)
class CellMask:
    """A threshold on a grid: cells failing any predicate become NaN. The
    grid keeps its shape, so the mask commutes with crops and strides."""
    predicates: tuple = ()


@dataclass(frozen=True)
class Coarsen:
    """One value per block of `factors` cells: the block's mean, min or max,
    leaving out NaN cells (a block of only NaN stays NaN). It changes the
    grid's shape, and averaging before a mask differs from after, so it runs
    exactly where the spec wrote it."""
    factors: tuple = (1, 1, 1)
    how: str = "mean"


# ---------------------------------------------------------------------------
# The Narrowing
# ---------------------------------------------------------------------------
@dataclass
class Narrowing:
    grid_ranges: list = None      # one AxisRange per grid axis; None = every cell
    rows: object = None           # a slice or row numbers; None = every row
    row_count: int = 0            # rows in the source, which `rows` applies to
    project: tuple = None         # the output variables; None = every variable
    post_ops: tuple = ()
    positions: tuple = None       # the source's coordinate variables

    def __post_init__(self):
        self.post_ops = tuple(self.post_ops)
        if self.project is not None:
            self.project = tuple(self.project)

    @property
    def box(self):
        """The grid box the read takes: one slice per axis, every cell when uncut."""
        return tuple(r.to_slice() for r in self.grid_ranges) if self.grid_ranges else EVERY_CELL

    def read_request(self, variables, on_grid):
        """What the reader is asked for: `variables` ({name: where it sits in
        the file}), cut to this narrowing's box on a grid or its rows on points."""
        if on_grid:
            return GridRequest(variables, self.box)
        return RowsRequest(variables, self.rows, self.row_count)


def post_op_read_vars(post_ops, positions):
    """The variables `post_ops` test, which must be read even when not output:
    every threshold's variable, and the coordinates for a box on points."""
    needed = set()
    for op in post_ops:
        if isinstance(op, (RowFilter, CellMask)):
            needed.update(p.var for p in op.predicates)
        if isinstance(op, RowFilter) and op.bbox is not None and positions:
            needed.update(positions)
    return needed


# ---------------------------------------------------------------------------
# Applying the post-read ops
# ---------------------------------------------------------------------------
def apply_post_ops(data, post_ops, positions):
    """Run `post_ops` on `data` ({name: array}, changed in place), in order."""
    for op in post_ops:
        if isinstance(op, RowFilter):
            _apply_row_filter(op, data, positions)
        elif isinstance(op, RowSample):
            _apply_row_sample(op, data)
        elif isinstance(op, CellMask):
            _apply_cell_mask(op, data)
        elif isinstance(op, Coarsen):
            _apply_coarsen(op, data)
        else:
            raise ValueError(f"unknown post-read op {op!r}")


def _apply_row_filter(op, data, positions):
    mask = _row_filter(op, data, positions)
    if mask is not None:
        _keep_rows(data, mask)


def _apply_row_sample(op, data):
    # A random sample here is sorted, so the rows keep their order; the one a
    # read takes (sample_rows) is not, and is kept as it was drawn so a seed
    # reproduces earlier outputs exactly.
    n = _row_count(data)
    if isinstance(op.factor, int):
        index = slice(None, None, op.factor)
    else:
        k = max(1, int(round(n * op.factor)))
        index = np.sort(sampling_rng().choice(n, size=k, replace=False))
    for var, arr in list(data.items()):
        if np.ndim(arr) in (1, 2) and len(arr) == n:
            data[var] = arr[index]


def _apply_cell_mask(op, data):
    mask = _cell_mask(op, data)
    if mask is None:
        return
    from vislang.runtime import provenance
    for var, arr in list(data.items()):
        if np.shape(arr) == mask.shape:
            if not np.issubdtype(arr.dtype, np.floating):
                arr = arr.astype(np.float32)      # ints can't hold NaN
                provenance.note_cast(var)         # the record says so
            arr[~mask] = np.nan
            data[var] = arr


def _apply_coarsen(op, data):
    shape = next((np.shape(a) for a in data.values() if np.ndim(a) == 3), None)
    for var, arr in list(data.items()):
        if np.ndim(arr) == 3 and np.shape(arr) == shape:
            data[var] = block_reduce(arr, op.factors, op.how)


def _row_filter(op, data, positions):
    """The rows (a boolean array) a RowFilter keeps, or None when it tests nothing."""
    mask = None
    if op.bbox is not None and positions:
        for axis, name in enumerate(positions):
            lo, hi = op.bbox.lo[axis], op.bbox.hi[axis]
            column = np.asarray(data[name])
            m = np.ones(len(column), dtype=bool)
            if lo is not None:
                m &= column >= lo
            if hi is not None:
                m &= column <= hi
            mask = m if mask is None else mask & m
    for p in op.predicates:
        m = p.holds(data[p.var])
        mask = m if mask is None else mask & m
    return mask


def _cell_mask(op, data):
    """The cells (a boolean grid) a CellMask keeps, or None when it tests nothing."""
    mask = None
    for p in op.predicates:
        values = np.asarray(data[p.var])
        if values.ndim < 2:
            raise ValueError(f"threshold on a grid needs a grid field; "
                             f"{p.var!r} has shape {values.shape}")
        m = p.holds(values)
        if mask is not None and m.shape != mask.shape:
            raise ValueError("threshold predicates reference grid fields of "
                             f"different shapes: {m.shape} vs {mask.shape}")
        mask = m if mask is None else mask & m
    return mask


def _keep_rows(data, mask):
    """Keep the rows where `mask` holds, in every array of that many rows."""
    for var, arr in list(data.items()):
        if np.ndim(arr) >= 1 and len(arr) == len(mask):
            data[var] = arr[mask]


def _row_count(data):
    """How many rows the point or table data has now: the most common length
    among its 1-D and 2-D arrays (a grid's 3-D arrays are not rows)."""
    counts = Counter(len(arr) for arr in data.values() if np.ndim(arr) in (1, 2))
    if not counts:
        raise ValueError("subsample after a threshold/region filter needs row "
                         "(particle/table) data")
    return counts.most_common(1)[0][0]


_REDUCE = {"mean": np.nanmean, "min": np.nanmin, "max": np.nanmax}


def block_reduce(arr, factors, how):
    """`arr` (any ndim) reduced over blocks of `factors` cells. A block cut short
    by the edge is reduced over the cells it holds, so the result has
    ceil(n / f) cells per axis — the shape a stride of f keeps. The mean of an
    integer field is float64; min and max keep the dtype."""
    a = np.asarray(arr)
    f = tuple(int(k) for k in factors)[:a.ndim]
    f = f + (1,) * (a.ndim - len(f))
    if all(k == 1 for k in f):
        return a.copy()
    floaty = np.issubdtype(a.dtype, np.floating)
    if how == "mean" and not floaty:
        a, floaty = a.astype(np.float64), True
    pad = [(0, (-n) % k) for n, k in zip(a.shape, f)]
    if any(p for _, p in pad):
        if floaty:
            fill = np.nan
        else:
            limits = np.iinfo(a.dtype)
            fill = limits.max if how == "min" else limits.min
        a = np.pad(a, pad, constant_values=fill)
    # Each block's cells laid out contiguously, in one fixed order, and reduced
    # along that last axis: the arithmetic (a mean's summation order) is then
    # the same however the array arrived — whole, or in slabs, or remote — so
    # the same request gives the same bits.
    split, out = [], []
    for n, k in zip(a.shape, f):
        split += [n // k, k]
        out.append(n // k)
    nd = a.ndim
    b = np.ascontiguousarray(a).reshape(split)
    b = b.transpose(tuple(range(0, 2 * nd, 2)) + tuple(range(1, 2 * nd, 2)))
    b = np.ascontiguousarray(b).reshape(out + [-1])
    if not floaty:
        return (np.min if how == "min" else np.max)(b, axis=-1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)   # an all-NaN block -> NaN
        return _REDUCE[how](b, axis=-1)


# ---------------------------------------------------------------------------
# Random row selection — seeded, so a spec is reproducible
# ---------------------------------------------------------------------------
# A fractional subsample draws rows at random. Left unseeded, the same spec over
# the same data yields different rows every run, which makes such a spec
# irreproducible by any means — including re-running it by hand. One generator
# is resolved per process and its seed is recorded in the provenance record, so
# separate samples stay statistically independent while each one can be
# reproduced exactly from its record. Integer strides never reach this.
_rng = None
_seed = None


def sampling_seed():
    """The seed in force, resolving one on first use. `VISLANG_SAMPLE_SEED`
    pins it, which is how a rerun reproduces an earlier draw."""
    global _rng, _seed
    if _rng is None:
        env = os.environ.get("VISLANG_SAMPLE_SEED")
        _seed = int(env) if env not in (None, "") else int.from_bytes(os.urandom(8), "big")
        _rng = np.random.default_rng(_seed)
    return _seed


def sampling_rng():
    sampling_seed()
    return _rng


def reset_sampling(seed=None):
    """Re-resolve the generator, optionally at a known seed (tests, rerun)."""
    global _rng, _seed
    _rng, _seed = None, None
    if seed is not None:
        os.environ["VISLANG_SAMPLE_SEED"] = str(seed)
    return sampling_seed()


def sample_rows(factor, total):
    """Which of `total` rows a subsample keeps: every `factor`-th row for an
    int, or a seeded random draw of that fraction of them for a float."""
    if isinstance(factor, int):
        return slice(None, None, factor)
    if not 0 < factor <= 1:
        raise ValueError(f"subsample fraction must be in (0, 1], got {factor}")
    return sampling_rng().choice(total, size=int(total * factor), replace=False)


# ---------------------------------------------------------------------------
# The static check: against the schema, before anything is read
# ---------------------------------------------------------------------------
def validate_narrowing(info, narrowing):
    """Raise a clear error for anything `narrowing` asks that the source `info`
    cannot give. `info` must list every variable, not just the projection:
    a threshold may test a variable that is read for it and then dropped."""
    if narrowing.grid_ranges is not None:
        grid = info.grid
        if not (isinstance(grid, (tuple, list)) and len(grid) == len(narrowing.grid_ranges)):
            raise ValueError(f"region/subsample: dataset grid {grid!r} does not have "
                             f"{len(narrowing.grid_ranges)} axes")
        for ax, (r, size) in enumerate(zip(narrowing.grid_ranges, grid)):
            for bound in (r.start, r.stop):
                # coords.py makes cell bounds whole; this guards any route
                # that skipped it, so the read never gets a fractional slice.
                if bound is not None and (isinstance(bound, bool) or not isinstance(bound, int)):
                    raise ValueError(f"region axis {ax}: cell bounds must be whole "
                                     f"indices, got [{r.start}:{r.stop}]")
            start = 0 if r.start is None else r.start
            stop = size if r.stop is None else r.stop
            if not (0 <= start < stop <= size):
                raise ValueError(f"region axis {ax}: [{start}:{stop}] out of bounds 0..{size}")
            if r.step < 1:
                raise ValueError(f"subsample axis {ax}: step {r.step} must be >= 1")

    if narrowing.project is not None:
        missing = set(narrowing.project) - set(info.variables)
        if missing:
            raise ValueError(f"fields: variables not in dataset: {sorted(missing)}")

    def check_box():
        if not info.positions:
            raise ValueError("region on points needs coordinate variables "
                             "(info.positions); set inspect(positions=('x','y','z'))")
        for v in info.positions:
            if v not in info.variables:
                raise ValueError(f"position variable {v!r} not in dataset")

    def check_predicates(predicates):
        for p in predicates:
            if p.var not in info.variables:
                raise ValueError(f"threshold variable {p.var!r} not in {info.variables}")
            if p.op not in _COMPARE:
                raise ValueError(f"threshold operator {p.op!r} invalid; "
                                 f"one of {list(_COMPARE)}")

    for op in narrowing.post_ops:
        if isinstance(op, RowFilter):
            if op.bbox is not None:
                check_box()
            check_predicates(op.predicates)
        elif isinstance(op, CellMask):
            check_predicates(op.predicates)
        elif isinstance(op, Coarsen):
            if op.how not in _REDUCE:
                raise ValueError(f"coarsen: how must be one of {list(_REDUCE)}, got {op.how!r}")
            if any(isinstance(k, bool) or not isinstance(k, int) or k < 1 for k in op.factors):
                raise ValueError(f"coarsen: block factors must be whole numbers >= 1, "
                                 f"got {op.factors}")
        elif isinstance(op, RowSample):
            f = op.factor
            if isinstance(f, bool) or not isinstance(f, (int, float)):
                raise ValueError(f"subsample factor must be int or float, got {f!r}")
            if isinstance(f, int) and f < 1:
                raise ValueError(f"subsample stride must be >= 1, got {f}")
            if isinstance(f, float) and not (0 < f <= 1):
                raise ValueError(f"subsample fraction must be in (0, 1], got {f}")
        else:
            raise ValueError(f"unknown post-read op {op!r}")
