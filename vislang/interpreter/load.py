"""Reading a source under a Narrowing, into a Cut.

    materialize(info, narrowing)          one Cut
    materialize_boxes(info, narrowings)   one Cut per box of the same file

Each reads `project` (the output variables) plus whatever the post-read ops
test; a variable read only to be tested is dropped after (a point set's
coordinates are kept: render needs them). The reader is asked only for the
part the narrowing's ReadRequest names; the post-read ops then run in the
order the spec wrote them, and the source's geometry is cut to match.
"""

import copy
import os

import numpy as np

from vislang.formats import geometry as geo
from vislang.formats.adapters import adapter_capabilities, get_adapter_for_info
from vislang.formats.schema import ReadRequest
from vislang.interpreter.cut import Cut
from vislang.interpreter.narrowing import (AxisRange, Coarsen, VoxelMask, apply_post_ops,
                                           post_op_read_vars)


def materialize(info, narrowing):
    """The Cut `narrowing` takes from the source `info` describes."""
    variables, extra = _read_set(info, narrowing)
    in_slabs = _read_in_slabs(info, variables + extra, narrowing)
    if in_slabs is None:
        data, done = _read(info, variables + extra, narrowing.read_request()), 0
    else:
        data, done = in_slabs
    return _settle(info, data, source_geometry(info), narrowing, variables, extra, done)


def materialize_boxes(info, narrowings):
    """[materialize(info, n) for n in narrowings], reading the file once when
    `shares_read` says each box's read would be the whole file anyway.

    The shared read carries what the boxes have in common — the row subsample,
    which the planner draws once per file for every box — over every variable
    any box needs. Each box then takes its own grid crop (a copy, so one box's
    NaN mask cannot reach another) and runs its own post-read ops."""
    narrowings = list(narrowings)
    if len(narrowings) < 2 or not shares_read(info) or not _same_rows(narrowings):
        return [materialize(info, n) for n in narrowings]
    read_sets = [_read_set(info, n) for n in narrowings]
    every_var = list(dict.fromkeys(v for variables, extra in read_sets
                                   for v in variables + extra))
    first = narrowings[0]
    whole = _read(info, every_var, ReadRequest(rows=first.rows, row_count=first.row_count))
    geometry = source_geometry(info)
    cuts = []
    for narrowing, (variables, extra) in zip(narrowings, read_sets):
        box = narrowing.read_request().box
        data = {v: np.array(whole[v][box]) if whole[v].ndim == 3 else whole[v]
                for v in variables + extra}
        cuts.append(_settle(info, data, geometry, narrowing, variables, extra))
    return cuts


def shares_read(info):
    """True when several boxes of this file are best cut from ONE read: point
    data (a box is a post-read mask over rows the read returns whole) and grids
    whose reader has no strided read (it reads the whole array per box anyway).
    A strided grid reader keeps one hyperslab read per box — smaller than the
    whole file, and never larger than the boxes asked for."""
    if info.positions or info.rows is not None:
        return True
    return not adapter_capabilities(info)['strided_read']


def _same_rows(narrowings):
    """True when every narrowing keeps the same rows, so one read serves all."""
    first = narrowings[0].rows
    for n in narrowings[1:]:
        if (n.rows is None) != (first is None):
            return False
        if isinstance(n.rows, slice) or isinstance(first, slice):
            if n.rows != first:
                return False
        elif n.rows is not None and not np.array_equal(n.rows, first):
            return False
    return True


def source_geometry(info):
    """The source's geometry, uncut, with a curvilinear grid's points read in.

    Inspect only marks those points (they are bulk data); here the reader reads
    them whole, and _settle cuts them with the same ranges as the arrays, so
    data and positions stay aligned. A reader that cannot read them leaves the
    grid in index space — the honest answer, never an invented one."""
    geometry = info.geometry
    if geometry is None:
        # A grid that states no geometry is placed in its own cell indices, so
        # a cut is written where it sits among the source's cells (marked as
        # cells: no physical position is claimed). Only for a grid read here —
        # a stand-in for a remote source keeps what the remote returned.
        if info.grid is not None and not info.positions and info.geometry_known:
            return geo.cell_placement(len(info.grid))
        return None
    if not isinstance(geometry, geo.CurvilinearUnread):
        return geometry
    read_points = getattr(get_adapter_for_info(info), 'read_geometry', None)
    return read_points(info.filepath) if read_points is not None else None


def _read_set(info, narrowing):
    """(output variables, variables read only for a post-read op to test)."""
    if narrowing.project is None:
        variables = list(info.variables)
    else:
        variables = list(narrowing.project)
        unknown = set(variables) - set(info.variables)
        if unknown:
            raise ValueError(f"Variables not found in file: {unknown}")
    tested = post_op_read_vars(narrowing.post_ops, info.positions or ())
    extra = sorted(tested - set(variables))
    missing = [v for v in extra if v not in info.variables]
    if missing:
        raise ValueError(f"threshold/region needs variable(s) {missing} "
                         f"not present in this dataset")
    return variables, extra


def _read(info, names, request):
    """{name: array}: the part of each variable `request` names, read through
    the source's reader."""
    reader = get_adapter_for_info(info)
    locations = {name: info.locations.get(name, name) for name in names}
    parts = reader.read_parts(info.filepath, locations, request)
    return {name: np.asarray(arr) for name, arr in parts.items()}


def _read_in_slabs(info, names, narrowing):
    """({name: array}, how many post-read ops it already ran), or None to read
    whole.

    A large coarsen is read and reduced a slab at a time, so the region never
    sits in memory whole. That works when every post-read op before the first
    Coarsen is a VoxelMask (each cell masked on its own), and when the reader
    cuts a box from the file (else every slab would read the whole file). The
    slab runs along the reader's slowest axis, a whole number of blocks thick.
    Reads under VISLANG_SLAB_MB take the plain path; the result is the same."""
    ops = narrowing.post_ops
    first = next((i for i, op in enumerate(ops) if isinstance(op, Coarsen)), None)
    if first is None or info.grid is None or len(info.grid) != 3:
        return None
    if not all(isinstance(op, VoxelMask) for op in ops[:first]):
        return None
    if not adapter_capabilities(info)['strided_read']:
        return None
    ranges = narrowing.grid_ranges or [AxisRange()] * 3
    bounds = [(r.start or 0, n if r.stop is None else min(r.stop, n), r.step or 1)
              for r, n in zip(ranges, info.grid)]
    counts = [max(0, -(-(stop - start) // step)) for start, stop, step in bounds]
    itemsize = max([info.itemsizes.get(v, 8) for v in names] + [8])
    total_mb = int(np.prod(counts)) * itemsize * len(names) / 2 ** 20
    slab_mb = _slab_mb()
    if total_mb <= slab_mb:
        return None

    axis = get_adapter_for_info(info).slab_axis
    block = int(ops[first].factors[axis])
    plane_mb = total_mb / max(counts[axis], 1)
    per_slab = max(block, int(slab_mb // max(plane_mb * block, 1e-9)) * block)
    start, stop, step = bounds[axis]
    box = [r.to_slice() for r in ranges]
    parts = {name: [] for name in names}
    for j in range(0, counts[axis], per_slab):
        box[axis] = slice(start + j * step, min(stop, start + (j + per_slab) * step), step)
        data = _read(info, names, ReadRequest(box=tuple(box)))
        apply_post_ops(data, ops[:first + 1], info.positions or ())
        for name in names:
            parts[name].append(data[name])
    return {name: np.concatenate(p, axis=axis) for name, p in parts.items()}, first + 1


def _slab_mb():
    try:
        return float(os.environ.get("VISLANG_SLAB_MB", 1024))
    except ValueError:
        return 1024.0


def _settle(info, data, geometry, narrowing, variables, extra, done=0):
    """The Cut: `data` after the post-read ops (all but the first `done`,
    which a slab read already ran), with `geometry` cut to match."""
    positions = info.positions or ()
    apply_post_ops(data, narrowing.post_ops[done:], positions)
    for name in extra:
        if name not in positions:
            data.pop(name, None)

    # Where the block read sits in the source. Without this a cropped grid
    # would be written at the source's origin, in the wrong place — and two
    # timesteps' cuts of one region would not line up.
    geometry = geo.narrowed(geometry, narrowing.grid_ranges)
    for op in narrowing.post_ops:          # a block's value sits at its centre
        if isinstance(op, Coarsen):
            geometry = geo.coarsened(geometry, op.factors)
    return Cut(info.filepath, info.filetype, data, variables, positions=info.positions,
               geometry=geometry, attributes=copy.deepcopy(info.attributes))
