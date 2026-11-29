"""Where a grid's samples sit in space.

A grid's geometry is one of:

    None               index space: the source does not say where it sits.
                       The honest answer — never invent an origin a file did
                       not state.
    Uniform            sample i on axis a sits at origin[a] + i * spacing[a].
                       `in_cells` marks a placement in the source's cell
                       indices rather than in physical units (see
                       cell_placement).
    Curvilinear        every sample's own (x, y, z), listed: a grid whose
                       rows bend (terrain-following), which no origin and
                       spacing can describe.
    CurvilinearUnread  a curvilinear grid whose positions are bulk data not
                       read yet: what inspect reports.
    CurvilinearSample  every few positions of a curvilinear grid, kept from
                       an overview: for pricing a box only, never for a cut.

The operations below take any of these; each is one `match` over the kinds.
A geometry also travels as arrays (in an .npz, over the wire, in the cache)
and as a JSON descriptor (in a schema); both encodings are at the end.
"""

import hashlib
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Uniform:
    origin: tuple
    spacing: tuple
    in_cells: bool = False


@dataclass(frozen=True, eq=False)
class Curvilinear:
    points: np.ndarray      # (nx, ny, nz, 3), indexed like the grid's arrays


@dataclass(frozen=True)
class CurvilinearUnread:
    itemsize: int | None = None      # bytes per coordinate, when the file says


@dataclass(frozen=True, eq=False)
class CurvilinearSample:
    points: np.ndarray      # every `steps`-th position from index 0
    steps: tuple


CURVILINEAR = (Curvilinear, CurvilinearUnread, CurvilinearSample)


# ---------------------------------------------------------------------------
# Building one
# ---------------------------------------------------------------------------
def uniform(origin, spacing, in_cells=False):
    """A Uniform geometry, or None if either part is not three finite numbers.

    None rather than a default is the point: a caller that cannot state the
    origin leaves the geometry unset instead of asserting one."""
    origin, spacing = _three(origin), _three(spacing)
    if origin is None or spacing is None:
        return None
    return Uniform(origin, spacing, in_cells)


def _three(v):
    try:
        a = np.asarray(v, dtype=float).reshape(-1)
    except (TypeError, ValueError):
        return None
    if a.size != 3 or not np.all(np.isfinite(a)):
        return None
    return tuple(float(x) for x in a)


def curvilinear(points):
    """A Curvilinear geometry, or None if `points` is not a grid of 3-vectors."""
    try:
        pts = np.asarray(points)
    except (TypeError, ValueError):
        return None
    if pts.ndim < 2 or pts.shape[-1] != 3 or not np.issubdtype(pts.dtype, np.number):
        return None
    return Curvilinear(pts)


def from_edges(left_edge, right_edge, cell_counts):
    """A Uniform geometry from a domain's bounding box and its cell counts
    (yt's domain_left_edge / domain_right_edge / domain_dimensions)."""
    try:
        lo = np.asarray(left_edge, dtype=float).reshape(-1)
        hi = np.asarray(right_edge, dtype=float).reshape(-1)
        n = np.asarray(cell_counts, dtype=float).reshape(-1)
    except (TypeError, ValueError):
        return None
    if not (lo.size == hi.size == n.size == 3) or np.any(n <= 0):
        return None
    return uniform(lo, (hi - lo) / n)


def cell_placement(ndim=3):
    """The placement of a whole grid that states no geometry: its own cell
    indices (origin 0, spacing 1), marked as cells. A cut of such a grid
    starts from this, so it is written where it sits among the source's
    cells — which is true of every grid — and never at a physical position.
    It is what lines a cut up with its source and its sibling cuts."""
    if ndim != 3:
        return None
    return Uniform((0.0, 0.0, 0.0), (1.0, 1.0, 1.0), in_cells=True)


def in_cells(geometry):
    """True for a placement in the source's cell indices."""
    return isinstance(geometry, Uniform) and geometry.in_cells


def is_physical(geometry):
    """True when the geometry places the grid in the source's own units."""
    return geometry is not None and not in_cells(geometry)


# ---------------------------------------------------------------------------
# Following a cut
# ---------------------------------------------------------------------------
def narrowed(geometry, ranges):
    """`geometry` as it applies to the block `ranges` cuts out (one per axis,
    anything with .start / .stop / .step, as a slice has), so a cropped,
    strided block still says where in the source it came from."""
    if not ranges:
        return geometry
    match geometry:
        case Uniform(origin, spacing, cells) if len(ranges) == len(origin):
            return uniform([o + (r.start or 0) * s for o, s, r in zip(origin, spacing, ranges)],
                           [s * (r.step or 1) for s, r in zip(spacing, ranges)],
                           in_cells=cells)
        case Curvilinear(points) if len(ranges) == points.ndim - 1:
            cut = tuple(slice(r.start, r.stop, r.step or 1) for r in ranges)
            # A copy, so the cut does not keep the whole source's points alive.
            return Curvilinear(np.ascontiguousarray(points[cut]))
        case _:
            return geometry         # nothing to cut, or a rank mismatch: never guess


def coarsened(geometry, factors):
    """`geometry` after a block reduction of `factors` cells per axis: one
    sample per block, at the block's centre. Uniform: spacing × f, origin
    moved by (f − 1)/2 cells, so a block cut short by the grid's edge is
    placed where a whole block would sit. Curvilinear: each block's mean
    position."""
    f = tuple(int(k) for k in factors)
    match geometry:
        case Uniform(origin, spacing, cells):
            k = np.asarray((f + (1,) * len(origin))[:len(origin)], dtype=float)
            o, s = np.asarray(origin, dtype=float), np.asarray(spacing, dtype=float)
            return Uniform(tuple(float(v) for v in o + (k - 1) / 2 * s),
                           tuple(float(v) for v in s * k), cells)
        case Curvilinear(points):
            from vislang.interpreter.narrowing import block_reduce
            pts = np.asarray(points, dtype=float)
            return Curvilinear(np.stack([block_reduce(pts[..., c], f, "mean")
                                         for c in range(pts.shape[-1])], axis=-1))
        case _:
            return geometry


# ---------------------------------------------------------------------------
# World coordinates -> cells: how a region in the data's own coordinates
# becomes the index crop a read takes
# ---------------------------------------------------------------------------
# A sample sits where `narrowed` and every writer put it: uniform sample i at
# origin + i * spacing, a curvilinear sample at its listed point. A world box
# keeps the samples whose position lies inside it, bounds INCLUSIVE — the rule
# a point-set region applies to its rows, so one box means the same thing on
# every kind of data.
_WORLD_EPS = 1e-9


def box_to_cells(geometry, grid, box):
    """The index block a world-coordinate box selects on a grid.

    `box` is {world axis 0|1|2: (lo, hi)}, either bound None for open. Returns
    ({index axis: (start, stop)}, clipped) — `stop` exclusive, only the axes
    the box narrows — where `clipped` names the world axes whose bound reached
    past the grid's own extent (clipped to it, as a point-set box is). Raises
    ValueError when no sample lies inside, or when the geometry cannot answer.

    Uniform: exact, per axis. Curvilinear: the smallest block of cells holding
    every point inside the box — a block that may also hold points outside it,
    since a curved grid's rows do not follow the box."""
    grid = tuple(int(n) for n in grid)
    match geometry:
        case None:
            raise ValueError("this grid does not say where it sits in space")
        case Uniform():
            return _uniform_box_to_cells(geometry, grid, box)
        case Curvilinear(points):
            return _listed_box_to_cells(np.asarray(points), grid, box)
        case CurvilinearSample(points, steps):
            return _sampled_box_to_cells(points, steps, grid, box)
        case CurvilinearUnread():
            raise ValueError("this grid's point positions are not read yet")


def _uniform_box_to_cells(geometry, grid, box):
    cells, clipped = {}, []
    for axis, (lo, hi) in sorted(box.items()):
        if axis >= len(grid):
            raise ValueError(f"axis {'xyz'[axis]} is not one of this "
                             f"{len(grid)}-D grid's axes")
        o, s, n = float(geometry.origin[axis]), float(geometry.spacing[axis]), grid[axis]
        if s == 0:
            raise ValueError(f"axis {'xyz'[axis]}: grid spacing is 0")
        first, last = o, o + (n - 1) * s                  # sample positions
        dlo, dhi = min(first, last), max(first, last)     # the axis' extent
        if (lo is not None and lo < dlo) or (hi is not None and hi > dhi):
            clipped.append("xyz"[axis])
        # Sample i is inside when lo <= o + i*s <= hi; a negative spacing
        # walks the axis backwards, which swaps which bound gives the first i.
        t_lo = -np.inf if lo is None else (lo - o) / s
        t_hi = np.inf if hi is None else (hi - o) / s
        if s < 0:
            t_lo, t_hi = t_hi, t_lo
        start = max(0, int(np.ceil(t_lo - _WORLD_EPS)) if np.isfinite(t_lo) else 0)
        stop = min(n, int(np.floor(t_hi + _WORLD_EPS)) + 1 if np.isfinite(t_hi) else n)
        if start >= stop:
            raise ValueError(
                f"the box on {'xyz'[axis]} ({_bound(lo)}, {_bound(hi)}) holds no "
                f"grid sample; this grid spans {dlo:g} to {dhi:g} on {'xyz'[axis]}")
        cells[axis] = (start, stop)
    return cells, clipped


def _listed_box_to_cells(points, grid, box):
    if points.shape[:-1] != grid:
        raise ValueError(f"the grid's points {points.shape[:-1]} do not match "
                         f"its shape {grid}")
    inside = np.ones(grid, dtype=bool)
    clipped = []
    for axis, (lo, hi) in sorted(box.items()):
        if axis > 2:
            raise ValueError(f"world axis {axis} is not one of x, y, z")
        coord = points[..., axis]
        if (lo is not None and lo < coord.min()) or (hi is not None and hi > coord.max()):
            clipped.append("xyz"[axis])
        if lo is not None:
            inside &= coord >= lo
        if hi is not None:
            inside &= coord <= hi
    if not inside.any():
        spans = ", ".join(f"{'xyz'[a]} {points[..., a].min():g} to "
                          f"{points[..., a].max():g}" for a in sorted(box))
        raise ValueError(f"the box holds no grid point; this grid spans {spans}")
    cells = {}
    for axis in range(len(grid)):
        other = tuple(a for a in range(len(grid)) if a != axis)
        hits = np.flatnonzero(inside.any(axis=other))
        start, stop = int(hits[0]), int(hits[-1]) + 1
        if (start, stop) != (0, grid[axis]):
            cells[axis] = (start, stop)
    return cells, clipped


_SAMPLED_BLOCKS = {}          # (sample digest, steps, grid, box) -> block: a
                              # series sharing one terrain sizes its box once


def _sampled_box_to_cells(sample, steps, grid, box):
    """An estimate of the block a world box selects, from every `steps`-th point.

    The sampled points are interpolated linearly back to every grid index (the
    last sampled layer carried on linearly to the grid's last index), one slab
    at a time, and the block is taken on those positions as on real ones, then
    widened by one grid index on every side. On a grid that bends smoothly
    between samples — terrain sampled finer than its hills — that is the exact
    block or a little more; a grid that bends within a sampled cell can select
    points it misses, which is why this prices a request and never cuts one.
    Unsampled at stride 1, it is the exact block."""
    sample = np.asarray(sample)
    steps = tuple(int(s) for s in steps)
    if len(steps) != len(grid) or len(grid) != 3 or sample.shape[:-1] != tuple(
            -(-n // s) for n, s in zip(grid, steps)):
        raise ValueError(f"the sampled points {sample.shape[:-1]} at every {steps} "
                         f"do not cover this grid {grid}")
    if all(s == 1 for s in steps):
        return _listed_box_to_cells(sample, grid, box)
    key = (hashlib.sha1(np.ascontiguousarray(sample).tobytes()).hexdigest(), steps,
           tuple(grid), tuple(sorted(box.items())))
    if key in _SAMPLED_BLOCKS:
        return _SAMPLED_BLOCKS[key]
    for axis, (lo, hi) in sorted(box.items()):
        # Wholly past every sampled point: only the unsampled edge layers (the
        # extrapolated ones) could be inside, and extrapolation is no measure.
        c = sample[..., axis] if axis <= 2 else None
        if c is not None and ((lo is not None and lo > c.max())
                              or (hi is not None and hi < c.min())):
            raise ValueError(f"the box lies past every sampled point on "
                             f"{'xyz'[axis]}; only the grid's own points place it")

    def weights(n, s, m):
        """Per grid index: the two sampled layers around it and the weight of
        the second (past the last layer: carried on from the last two)."""
        if m == 1:
            z = np.zeros(n, dtype=int)
            return z, z, np.zeros(n)
        pos = np.arange(n) / s
        lo = np.minimum(np.floor(pos).astype(int), m - 2)
        return lo, lo + 1, pos - lo

    (i0, i1, wi), (j0, j1, wj), (k0, k1, wk) = (
        weights(n, s, m) for n, s, m in zip(grid, steps, sample.shape[:3]))
    S = sample.astype(np.float32, copy=False)
    # Along y and z for every sampled x layer; each grid x slab is then a blend
    # of two of these — the full grid's positions are never held at once.
    A = S[:, j0] * (1 - wj)[None, :, None, None] + S[:, j1] * wj[None, :, None, None]
    A = A[:, :, k0] * (1 - wk)[None, None, :, None] + A[:, :, k1] * wk[None, None, :, None]
    hit = [np.zeros(n, dtype=bool) for n in grid]
    for i in range(grid[0]):
        P = A[i0[i]] * (1 - wi[i]) + A[i1[i]] * wi[i]
        inside = np.ones(P.shape[:2], dtype=bool)
        for axis, (lo, hi) in box.items():
            if axis > 2:
                raise ValueError(f"world axis {axis} is not one of x, y, z")
            if lo is not None:
                inside &= P[..., axis] >= lo
            if hi is not None:
                inside &= P[..., axis] <= hi
        if inside.any():
            hit[0][i] = True
            hit[1] |= inside.any(axis=1)
            hit[2] |= inside.any(axis=0)
    clipped = [("xyz"[a]) for a, (lo, hi) in sorted(box.items())
               if (lo is not None and lo < sample[..., a].min())
               or (hi is not None and hi > sample[..., a].max())]
    if not hit[0].any():
        spans = ", ".join(f"{'xyz'[a]} {sample[..., a].min():g} to "
                          f"{sample[..., a].max():g}" for a in sorted(box))
        raise ValueError(f"the box holds no grid point; the sampled points span {spans}")
    cells = {}
    for axis, n in enumerate(grid):
        h = np.flatnonzero(hit[axis])
        start, stop = max(0, int(h[0]) - 1), min(n, int(h[-1]) + 2)
        if (start, stop) != (0, n):
            cells[axis] = (start, stop)
    if len(_SAMPLED_BLOCKS) > 256:
        _SAMPLED_BLOCKS.clear()
    _SAMPLED_BLOCKS[key] = (cells, clipped)
    return cells, clipped


def _bound(v):
    return "open" if v is None else f"{v:g}"


# ---------------------------------------------------------------------------
# As arrays: in a file, over the wire, in the cache
# ---------------------------------------------------------------------------
# In an .npz that save() writes, under reserved keys (the `sieve_` prefix is
# never a variable):
#   Uniform      sieve_origin (3,), sieve_spacing (3,)
#                + sieve_in_cells (a 0-d marker) for a placement in cells
#   Curvilinear  sieve_points (nx, ny, nz, 3)
ARRAY_KEYS = ("sieve_origin", "sieve_spacing", "sieve_in_cells", "sieve_points")

# Between the remote reducer and this side, and in the extent catalog, a cut's
# geometry is ONE array under this reserved name, so it can be requested,
# cached and reused like a variable: shape (0,) = index space, (2, 3) =
# uniform [origin, spacing], (3, 3) = uniform in cells [origin, spacing,
# zeros], (..., 3) with ndim >= 3 = curvilinear.
GEOMETRY_KEY = "sieve_geometry"


def to_arrays(geometry):
    """{reserved key: array} for an .npz; {} when there is nothing to store."""
    match geometry:
        case Uniform(origin, spacing, cells):
            out = {"sieve_origin": np.asarray(origin, dtype=float),
                   "sieve_spacing": np.asarray(spacing, dtype=float)}
            if cells:
                out["sieve_in_cells"] = np.array(1)
            return out
        case Curvilinear(points):
            return {"sieve_points": np.asarray(points)}
        case _:
            return {}


def from_arrays(arrays):
    """The geometry stored among `arrays` (an .npz's members, a remote
    reply), in either form above, or None when they hold none."""
    if GEOMETRY_KEY in arrays:
        return decode(arrays[GEOMETRY_KEY])
    if "sieve_points" in arrays:
        return curvilinear(arrays["sieve_points"])
    if "sieve_origin" in arrays and "sieve_spacing" in arrays:
        return uniform(arrays["sieve_origin"], arrays["sieve_spacing"],
                       in_cells="sieve_in_cells" in arrays)
    return None


def encode(geometry):
    """The geometry of one cut as the single array GEOMETRY_KEY carries."""
    match geometry:
        case Uniform(origin, spacing, cells):
            rows = [origin, spacing] + ([(0.0, 0.0, 0.0)] if cells else [])
            return np.asarray(rows, dtype=float)
        case Curvilinear(points):
            return np.asarray(points)
        case _:
            return np.zeros((0,))


def decode(arr):
    """The inverse of encode: a geometry, or None for index space."""
    arr = np.asarray(arr)
    if arr.shape == (2, 3):
        return uniform(arr[0], arr[1])
    if arr.shape == (3, 3):
        return uniform(arr[0], arr[1], in_cells=True)
    if arr.ndim >= 3 and arr.shape[-1] == 3:
        return curvilinear(arr)
    return None


# ---------------------------------------------------------------------------
# In a schema: what inspect can say without reading bulk data
# ---------------------------------------------------------------------------
# A schema travels as JSON (the remote inspect report, the extent catalog), so
# it carries a description, never the points themselves:
#   None                                       index space
#   {"kind": "uniform", "origin", "spacing"}   complete (+ "space": "cells")
#   {"kind": "structured"}                     the points exist; bulk data
#                                              (+ "itemsize" when known)
def descriptor(geometry):
    """The JSON-safe description of `geometry` for a schema."""
    match geometry:
        case Uniform(origin, spacing, cells):
            out = {"kind": "uniform", "origin": [float(v) for v in origin],
                   "spacing": [float(v) for v in spacing]}
            if cells:
                out["space"] = "cells"
            return out
        case CurvilinearUnread(itemsize) if itemsize:
            return {"kind": "structured", "itemsize": int(itemsize)}
        case Curvilinear() | CurvilinearUnread() | CurvilinearSample():
            return {"kind": "structured"}
        case _:
            return None


def from_descriptor(desc):
    """The inverse of descriptor: a geometry (a curvilinear one still unread),
    or None for index space."""
    if not isinstance(desc, dict):
        return None
    if desc.get("kind") == "uniform":
        return uniform(desc.get("origin"), desc.get("spacing"),
                       in_cells=desc.get("space") == "cells")
    if desc.get("kind") == "structured":
        return CurvilinearUnread(desc.get("itemsize"))
    return None
