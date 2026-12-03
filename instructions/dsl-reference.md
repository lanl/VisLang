# DSL Reference

A spec is a plain Python file — always `spec.py`, edited in place — executed by
`run_pipeline("spec.py")`. The form names below are injected into the spec's
namespace — **do not import them**. Each form takes a node and returns a node, so
they chain. Calling a form runs nothing; it builds an AST node. Only a **sink**
(`render`, `save`) triggers execution.

How a run works: the interpreter walks the chain, inspects the `source`,
**static-checks** the request against the schema (raising before any bulk read),
**fuses** the narrowing forms into one read, then materializes and runs the sink.
A spec with no sink is dry-run (the inferred plan is reported; nothing is read).

## source(uri, reader=None, positions=None) -> node
Starts a chain; names the dataset.
- `uri` — a local path to **one file** (globs are rejected); a remote
  `ssh://[user@]host/path` / `user@host:/path`; or a **folder** (a *timeseries* —
  see below).
- `reader` — the reader to use instead of the one Sieve would pick: a built-in's
  name (`"hdf5"`, any case), a trusted reader's name or key (`"sha256:…"`), or
  the path of a reader file. It runs only if trusted (`sieve adapter add`, or
  accepted by `submit_adapter`); naming a file does not trust it. A named
  reader is not asked whether it claims the file. Over a folder it reads every
  timestep; on a remote source it is shipped to the host by hash.
- `positions` — `('x','y','z')` override naming the coordinate variables when
  auto-detection can't tell (point data with unusual names).

**A folder is a timeseries.** One file per timestep, named `…#N` where N is the
timestep number (e.g. `run#8.hdf5`). The interpreter maps the rest of the chain
over every timestep (same narrowing per file) and, for `save`, writes one file
per timestep. Select a range with `timesteps(...)`. `render` over a series is not
supported — pick a single timestep or use `save`.

## fields(node, keep) -> node
Keep only `keep` (a name or list of names); the rest are dropped. Validated
against the schema (unknown names raise).

## region(node, x=(a,b), y=(c,d), …, coords=None) -> node
Keep a per-axis box, given in the data's **own coordinates**: the ones ParaView
shows on its axes. `None` is an open end.

| Data | The numbers are | What is kept |
|---|---|---|
| Point data | world coordinates (the position variables) | points inside the box, bounds inclusive |
| A grid that states where it sits (VTK origin/spacing or listed points, yt domain edges, a VisLang `.npz`) | world coordinates | grid samples inside the box, bounds inclusive |
| A grid that does not (HDF5, raw, a plain `.npz`) | cell indices — which ARE its world coordinates (origin 0, spacing 1, as VTK reads it) | cells `[a:b)` |
| A cut Sieve saved from such a grid | its source's cell indices (the file is placed among them) | the source's cells `[a:b)` the file holds |

On a grid the box becomes an index crop pushed into the read (a hyperslab
where the format allows, HDF5/FITS; else read-then-crop). A world box on a
uniform grid selects exactly the samples inside it; on a curvilinear grid
(`.vts`, terrain-following) it selects the smallest block of cells holding
every point inside it — a block that may also hold points outside, since the
grid's rows do not follow the box. A box reaching past the grid is clipped to
it, and the clip is reported; a box holding no sample raises.

**Cells are whole indices.** A cell bound written as a whole-number float
(`x=(2.0, 6.0)`, as a CSV or arithmetic gives it) is read as `x=(2, 6)`; a
fraction (`x=(2.5, 6)`) raises before any read and names the two whole boxes
nearest it (`x=(2, 6)` or `x=(3, 6)`) — it is never rounded for you. World
coordinates have no such rule.

**`coords=` pins the meaning** where it matters, so a spec does not change
meaning when it runs on another file:
- `coords="cells"` — cell indices `[a:b)`, even on a grid with geometry.
  Refused on point data (it has no cells).
- `coords="world"` — world coordinates. A grid that does not say where it sits
  raises instead of reading the numbers as cells.

Left out, the planner decides from the file. The dry run shows the decision and
the cells a world box selected (`region x 10.5..22.0 (world) -> cells x [21:45]`),
and every output's provenance records it: `resolved.region_coords` (how the
numbers were read, when the spec left it open) and `resolved.region_cells` (the
cells a world box selected).

A world box costs nothing extra on a uniform grid (origin + spacing are
metadata). On a curvilinear grid the point positions are bulk data: a local
run reads them to place the box, and a remote run places it next to the data,
so this side checks it against the whole grid. Its **price** follows the box
when an overview of the same timesteps has cached the positions at a stride
(the catalog keeps them with every cut): interpolated back to every index,
they size the block, plus one cell each side — an estimate, said so in the
estimate's notes; the cut itself is always placed on the file's own points.
With no cached positions (or a box lying past every sampled point) the box is
priced as the whole grid, an upper bound. The positions that cross with a
curvilinear cut (three numbers per point) are priced too.

### A box placed by its centre: region(node, center=..., size=...)
Give the box's centre and edge length instead of axis ranges. The box is
**centre ± size/2**, in the coordinates `region` already uses (the data's own,
or `coords=`). On a uniform grid in world coordinates the centre maps to its
cell and the size to a cell count, so every box of one size keeps one shape at
every timestep. `center` takes one of three shapes:
```python
region(data, center=(524.99, 174.51, 781.43), size=30)   # stays put (one file, or every timestep)

region(series, size=30, center=[                          # one box per timestep
    # step   x       y       z     [size]
    (279, 524.99, 174.51, 781.43),
    (300, 526.10, 175.02, 780.88, 40),                   # this row only: 40
])

region(series, center="halo_track.csv", size=30)          # the same rows, from a file
```
- A **row** is `(step, x, y[, z][, size])`: `step` is the `#N` timestep label;
  the optional trailing `size` overrides `size=` for that row only. A row's
  size may also be a per-axis tuple, e.g. `(279, 1, 2, 3, (30, 30, None))`.
- `size` is one number or one per coordinate; `None` keeps that axis whole, and
  an axis the centre leaves out is kept whole (a fire tracked on `(x, y)` keeps
  every vertical level). It may be left out when every row has its own size.
- Rows of 3 values are 2-D and rows of 5 are 3-D with a size; a 4-value row
  `(step, a, b, c)` is read as a 3-D centre unless another row, a fixed centre
  or a per-axis `size` says the centres are 2-D (then `c` is that row's size).
- A centre with **no step** is a box that stays put: on one file it is that
  box, and over a timeseries it is the same box at every selected timestep.
- A track file is a CSV with header `step,x,y[,z][,size]` (blank lines and `#`
  comments allowed), one row per timestep, path relative to the working
  directory. A `size` cell overrides `size=` for its row; a blank one does not.
  The planner reads the file once, before any data read, inlines its rows into
  the plan (so a remote run never needs the file) and records its sha256 in
  provenance.
- Give axis ranges, `center=` or `bounds=` (below), not two of them; `size`
  only goes with `center=`.
  Rows (a box per timestep) on a single-file source raise.
- **Checked before any bulk read:** every selected timestep needs a row (drop
  timesteps with `timesteps(...)`; rows beyond the selection are fine), and a
  row for a timestep that is not in the folder raises.
- A grid box crossing the edge is **clipped** to the grid and the clip is
  reported; a box with nothing left raises. Point boxes are not clipped, and
  periodic wrap-around (a halo straddling a cosmology box edge) is not handled.
- The dry run lists each timestep's box; every output's provenance records them
  under `resolved.region_boxes`. Over a remote folder the extent catalog keys
  each timestep on its own centre and size, so it reuses a cached box only on
  an exact match.

### Several named boxes: region(node, center={tag: …}, size=...)
Name each box with a **tag** (a string), the way you would assign it to a
variable, and every box is cut and written to its own output. Each tag takes
either shape above — rows, or a centre that stays put:
```python
boxes = region(series, size={"v1": 20, "v2": 40}, center={
    "v1": [
        # step  x    y    z   [size]
        (10,   50,  60,  70),
        (11,   52,  61,  70),
        (12,   54,  62,  71, 25),                       # v1 grows at #12
    ],
    "v2":   [(10, 200, 40, 90), (12, 198, 42, 88)],     # gone at #11
    "core": (150, 150, 150),                            # stays put: every timestep
})
save(boxes, "roi.vti")   # roi/v1/…, roi/v2/timestep#10,#12.vti, roi/core/…, roi/roi.pvd

# On one file: one centre per tag; size may differ per tag.
save(region(snapshot, center={"core": (150, 150, 150), "jet": (40, 151, 150)},
            size={"core": 40, "jet": (10, 10, 60)}), "boxes.vti")   # boxes/core.vti, boxes/jet.vti
```
- A box's size comes from, most specific first: the row's own size, its tag's
  entry in `size={tag: …}`, or a plain `size=` shared by every tag. A tag left
  out of the dict must give a size on every row.
- Every centre has the same number of coordinates, across all tags.
- A tag names its box's output, so it is letters, digits, `_`, `-` or `.`, not
  starting with `.`; two tags must differ by more than case.
- A track file names its boxes with a leading `tag` column:
  `tag,step,x,y[,z][,size]` (rows sharing a step are separate boxes) or
  `tag,x,y[,z][,size]` for boxes that stay put. `size={tag: …}` works with it
  too.
- **The tag is the box's identity**, and the interpreter cannot check it: it
  does not know that `v1` at #11 is the same object as `v1` at #10. Whoever
  wrote the centres — you, or the tracker that produced the CSV — vouches for
  that; provenance records the track file's hash.
- **Gaps are allowed**: a tag lists only the timesteps its box exists at, and
  timesteps where no tag has a box are not read. A tag naming a timestep with no
  file raises; a tag with no box inside `timesteps(...)` is skipped with a note;
  a selection where no tag has a box raises. All of this — and every box against
  the grid — is checked before any read.
- **Output**: one per tag under the sink path — a timeseries folder
  `<dir>/<tag>/timestep#N.<ext>` per tag (each one readable with `source()`), or
  `<dir>/<tag>.<ext>` on one file. One format is chosen for every tag. Each
  output carries its own provenance record: `resolved.region_tag` and that tag's
  boxes only.
- **Reads**: each file is inspected once. Point data, and grid formats that read
  whole then slice, are read once per file with every box cut from that read;
  HDF5/FITS grids read one hyperslab per box.
- One named-box region per chain. `render` refuses named boxes: render a plain
  region for one box, or open the saved boxes in ParaView.
- **Remote**: every box runs in one remote job. The extent catalog keys each box
  by its centre and size, not its tag, so renaming a tag still reuses it.

### A box given by its bounds: region(node, bounds=...)
The same box as `x=(lo, hi), y=…, z=…`, but it can change per timestep, carry a
name, or come from a file, as a centre box can. One `(lo, hi)` pair per axis,
**in x, y[, z] order**; `bounds` takes the same shapes as `center`:
```python
region(data, bounds=((10, 50), (0, 40), (5, 25)))      # one box (identical to x=, y=, z=)

region(series, bounds=[                                 # one box per timestep
    # step  (xlo, xhi)    (ylo, yhi)      (zlo, zhi)
    (3,  (515, 535),     (164.5, 184.5), (771.4, 791.4)),
    (19, (512.5, 537.5), (162, 187),     (768.9, 793.9)),
])

region(series, bounds="boxes.csv")                     # the same rows, from a file

boxes = region(series, bounds={                         # named boxes, either shape per tag
    "halo":  [(3, (515, 535), (164.5, 184.5), (771.4, 791.4)),
              (19, (512.5, 537.5), (162, 187), (768.9, 793.9))],
    "field": ((460, 520), (130, 170), (740, 780)),      # stays put: every timestep
})
save(boxes, "boxes.vtp")   # boxes/halo/timestep#3,#19.vtp, boxes/field/…, boxes/boxes.pvd
```
- **The meaning is exactly the fixed box's** at that timestep: world
  coordinates on points and on a grid with geometry, bounds inclusive; cells
  `[lo, hi)` on a grid without. `coords=` applies to every box. The numbers are
  never turned into a centre and size, so a particle exactly on a bound stays
  in and cell bounds are not rounded.
- `None` is an open end; `(None, None)` keeps that axis whole (as leaving an axis
  out of `x=/y=/z=` does). A box whose every axis is whole raises. Both bounds
  given need `lo < hi`. Every box in one region has the same number of pairs.
- A **row** is `(step, (lo, hi), (lo, hi)[, (lo, hi)])`: the `#N` label, then
  the pairs. A box with no step stays put. Coverage, gaps, outputs, the ParaView
  index and provenance are the same as for centre boxes (above).
- On a grid a box crossing the edge is clipped and the clip reported; a box with
  nothing left raises, naming the timestep and axis. Point boxes are not clipped.
- **No `size=`**: a bounds box already says its extent.
- **Centre tags and bounds tags may share one region** when both are `{tag: …}`
  dicts with different names. `size=` then sizes the centre tags only, and the
  outputs follow the centre tags, then the bounds tags:
  ```python
  region(series, center={"probe": (300, 300, 300)}, size=20,
         bounds={"halo": [(3, (515, 535), (164, 184), (771, 791))]})
  ```
  Any other mix of `center=`, `bounds=` and axis ranges raises, and a file on
  either side cannot be mixed (put every box in one file).
- A **min/max track file** has one of these headers (case-insensitive; blank
  lines and `#` comments allowed); a blank bound cell is open-ended:
  ```
  step,xmin,xmax,ymin,ymax[,zmin,zmax]          one box per timestep
  tag,step,xmin,xmax,ymin,ymax[,zmin,zmax]      named boxes over a series
  tag,xmin,xmax,ymin,ymax[,zmin,zmax]           named boxes that stay put
  ```
  `bounds="f.csv"` reads only these, and `center="f.csv"` only the centre
  headers; each names the other keyword when handed the wrong kind. As with a
  centre file, the planner reads it once, inlines its rows, and records its
  sha256.
- The dry run lists each timestep's box. Over a remote folder the catalog keys
  each timestep on its own bounds and reuses a cached box only on an exact match.

## subsample(node, factor) | subsample(node, x=…, y=…, z=…) -> node
Reduce resolution. A factor is an **int stride** (keep every f-th) or a **float
fraction** in (0,1]. A single `factor` is uniform; per-axis `x=/y=/z=` is for
grids. On point data use a single factor (stride or fraction of rows).
`region` and `subsample` on the same grid compose into one strided crop.

**Order matters next to `threshold`/point-`region`:** `subsample` means "every
Nth of *what's left*", so on point data `threshold(...)` then `subsample(...)`
samples the survivors, while the reverse samples first and thresholds the
sample. The interpreter is faithful to the written order (a subsample written
after a threshold/bbox runs post-read instead of being pushed into the read).

## coarsen(node, f, how="mean") | coarsen(node, x=…, y=…, z=…, how=…) -> node
Reduce a **grid's** resolution by **summarizing blocks**: one value per block
of `f` cells along each axis (or `x=/y=/z=` per axis; an axis left out keeps
every cell), the block's `"mean"`, `"min"` or `"max"`. Where `subsample` keeps
some cells, `coarsen` computes one value from all of them — so a sharp feature
narrower than a block survives a `min`/`max` (it is averaged away by a `mean`,
and hit or missed by a stride).
```python
coarsen(region(fields(src, ["pressure"]), x=(0, 4096)), 8, how="min")
```
- Factors are whole numbers of cells. Blocks start at the first cell the read
  keeps; a block cut short by the grid's edge is reduced over the cells it
  holds, so the result has ceil(n/f) cells per axis — the shape a stride of `f`
  keeps.
- Each value is placed at its **block's centre** (origin moved by (f−1)/2
  cells, spacing × f; an edge block cut short sits where a whole one would).
  The provenance record says the values are block means/minima/maxima, not
  source values.
- **Order:** a `region` is a box of the source, written before or after (the
  same result). A `subsample` must come **before** a coarsen (it thins the cells
  the blocks are made of); after one it is refused. A `threshold` before masks
  cells, which the blocks then leave out (a block of only masked cells is NaN);
  after, it masks the block values — two different answers, both honored.
- **Cost:** every cell of the region is read (no stride is pushed into the
  read); only the result is smaller. The estimate prices it that way: over a
  remote source its `read on the server` is the whole region while `over the
  wire` is the result, and a read over `VISLANG_BUDGET_READ_BYTES` (default
  100 GiB) is held for confirmation like an over-budget transfer. A region
  larger than `VISLANG_SLAB_MB` (default 1024) is read and reduced slab by slab,
  so it never sits in memory whole; the result is the same bits either way.
- Grids only: on point data it raises (use `subsample`). The mean of an integer
  field is float64; min and max keep the type.
- Over a remote source the reduction runs next to the data, like the other
  forms. A later request that starts with the same chain and adds a
  `threshold` (or another `coarsen`) is served from the cached result, the rest
  computed locally (see "Reuse of cached results" under `threshold`).

## threshold(node, "var op value") -> node
Keep elements where the predicate holds, e.g. `"density > 0.5"`. Operators:
`< <= > >= == !=`; the right-hand side is a scalar. Works on both modalities:
- **Point/table data:** drops the failing rows (a row filter).
- **Grids:** NaN-masks the failing voxels — the cube keeps its shape (masked
  voxels render dark/transparent; ints are cast to float32 to hold NaN).
The predicate variable does not need to be in `fields(...)` — it is read for
the mask, then dropped. Multiple `threshold`s AND together; combine with
`region` freely.

### Reuse of cached results (remote sources)
A remote result is kept in the extent catalog under its chain of forms, **in
written order**. A later request is served from it, with nothing read next to
the data, when:
- it is the same chain (an exact match), or a region/stride cut of a cached
  region/stride (a superset sliced down);
- the cached chain is the request's own **start**, form for form in written
  order, and what the request adds after it is `threshold`s and `coarsen`s —
  these run locally on the cached values, exactly as after a fresh read
  (`threshold(subsample(A, 2), "x < 2")` from a cached `subsample(A, 2)`);
- or the cached chain ends in thresholds **looser** than the request's in the
  same place, on the same variable (`x < 1` from a cached `x < 2`).

Order is part of the meaning, so `[subsample, threshold]` never serves
`[threshold, subsample]` (on points a sample of the survivors is not the
survivors of a sample), and a threshold before a `coarsen` never serves one
after it. A stride the cache cannot give (3 from 2), a looser request, or a cut
on a variable not cached under that start goes to the remote. The variable a
cut reads must be cached under that start too. A looser cached threshold on an
integer grid is tightened only while its float32 mask cast was exact (|v| ≤
2**24). Derived results are stored under their own chain, so asking again is an
exact match. Named boxes reuse exact matches only.

The **estimate asks the cache the same question** (from its index; no array is
read): a request it would serve is priced at 0 read on the server and 0 over
the wire and is not held; one partly cached (some variables, some timesteps) is
priced for the rest. Where the cache cannot be asked — no session to identify
the file, named boxes — the whole request is priced, and the estimate says so.

## timesteps(node, start, stop) / timesteps(node, [labels]) -> node
Time-axis selection for a **folder (timeseries)** source, by `#N` label (the
integer in each filename):

```python
timesteps(src, 1000, 5000)           # every label in [1000, 5000], inclusive
timesteps(src, [1000, 3000, 9000])   # exactly these labels (any order)
```

Only the selected files are read, priced and fetched. Read once before the
interpreter maps the rest of the chain over them — it is not a per-file
narrowing. Using it on a single-file source raises a clear error, and so does a
selection that matches no file (the error names the labels the folder has).

## compress(node, variables, error_bound, mode="auto") -> node
Error-bounded compression of the named variables (SPERR/Zstd, in-memory).
Storage only — it does **not** cheapen a render.

## save(node, path) -> (sink)
Write the materialized result to disk. The output format follows `path`'s
extension when it's a known one (`.npz`, `.hdf5`/`.h5`, `.gio`, `.vti`, `.vts`,
`.vtp`, `.vtk`, `.vtkhdf`, `.nc`); with no recognized extension it **preserves the
source's format** (HDF5, npz, GenericIO, and VTK today; other formats fall back to `.npz`
with a note until a writer exists).

**An extension is a conversion request.** `save(box, "roi.vti")` over an HDF5
source writes VTK — that is how you hand a narrowed result to ParaView. Two
limits: conversion never **resamples** (a grid cannot become a point set or the
reverse — that is a computation, not a format change, and it raises), and a
format read through a generated reader can be converted *out of* but never
*into* (writers are trusted-library only).

**VTK targets.** `.vti` holds an evenly spaced grid (an origin and one spacing
per axis), `.vts` a grid with every point's own position, `.vtp` a point set,
and `.vtk`/`.vtkhdf` any of them. A cropped or strided grid records where it was
cut, so the output lands in the right place in world space and ROIs from
different timesteps line up. Unstructured meshes (`.vtu`) are not supported in
either direction — narrowing one needs connectivity-aware `region`/`subsample`.

**Curvilinear grids (`.vts` sources).** Some grids list each point's position
because no origin + spacing can describe them — a terrain-following grid has
regular x and y, but its z starts on the ground and so differs from column to
column. `region`/`subsample` cut those positions exactly as they cut the data,
and the result keeps them: with no extension it is written as `.vts`; asking
for `.vti` raises (it would put the data in the wrong place); `.npz` keeps the
positions beside the data (`sieve_points`). HDF5 and netCDF have no slot for
them — the values are written, and the record says the positions were not.

**A grid that states no geometry** (HDF5, raw) is placed in its **source's
cells**: a cut is written with origin = its first cell and spacing = its stride
(`.vti`, `.npz`), marked as cells (`sieve_in_cells`) and recorded as
`units: source cells`. No physical position is claimed — cell i of a grid sits
at i — but an overview and a detail cut overlay in ParaView, named boxes land
apart, and a saved cut is re-cut in its source's numbering (`region(x=(10,
15))` on it means the source's cells 10–14). A netCDF-4 output carries the same
placement as coordinate variables `x`, `y`, `z` labelled as cell indices
(`units = "1"`, `sieve_units = "source cells"`, global `sieve_in_cells = 1`); a
plain HDF5 output gets no coordinate datasets for it.

**`.npz` output** keeps a grid's place in space too, under reserved keys
(`sieve_origin` + `sieve_spacing` [+ `sieve_in_cells`], or `sieve_points`), so a
saved `.npz` can be `source()`d and cut again and still land in the right place. The npz reader
sees a grid when every array shares one shape, particles when every array is
one column of the same length.

GenericIO output is a single
unpartitioned file with **no extension** (its snapshots are named by convention),
and it needs equal-length 1-D columns of a pygio-writable dtype plus the box
geometry from the source header — a result that can't satisfy that (a grid, an
unsupported dtype, a header with no `phys_scale`) degrades to `.npz` with a note
saying why, rather than inventing the missing metadata. An explicit `.gio` path
raises instead of degrading. A **folder (timeseries)** source writes one file per
timestep into the `path` directory, named `timestep#N.<ext>` — itself a valid
timeseries folder. A series converts the same way a single file does: an
extension on the path names the per-timestep format and the directory takes the
stem, so `save(series, "roi.vti")` writes `roi/timestep#0.vti`,
`roi/timestep#1.vti`, … The whole folder commits to one format before anything
is written, so a series is never a mix. Named boxes write one output per tag
under the directory (see `region`), all in one format.

**Opening a series in ParaView.** A `.vti`/`.vts`/`.vtp` series stores each file's
`#N` as `TimeValue` field data, and the folder gets an index, `<dir>/<dir>.pvd`
(a ParaView collection): open that one file. Each named box is its own block at
its own timesteps, so a box absent at a timestep is absent there — opened as
separate file series, ParaView would number each folder 0, 1, 2… and hold a
box's last file across a gap. Legacy `.vtk` and `.vtkhdf` get neither: ParaView
reads no `TimeValue` from legacy files, and its collection reader cannot list
either format.

**Every output carries a provenance record** — a YAML document with the spec,
the input's fingerprint, the output's `data_sha256`, and a plain-words
explanation of each step — embedded in the file where the format allows, in a
`.<name>.sieve-prov.yaml` beside it where it does not. Read it with the
`provenance` tool. See `vislang://instructions/provenance`.

## render(node, cmap=None, opacity=None) -> (sink)
Serve the headless k3d browser viewer; prints its URL. Renders everything the
node describes — narrow upstream to show less. `cmap` is `'green'`, a matplotlib
name, or `None`; `opacity` overrides the k3d transfer function. 3-D fields render
as volumes; point data as a cloud + density volume (coords from `info.positions`).
One dataset per render: named boxes (`region(center={tag: …})`) are refused —
`save` them and open the `.pvd` in ParaView. See `vislang://instructions/rendering`.

## MCP tools (called directly, not in the spec)
- `inspect(filepath, positions=None)` — the schema (variables, dimensions),
  metadata only. Use it to write the spec. Same engine as `source()`.
- `estimate_render_cost(filepath)` — predicted browser payload + disk cost.
- `run_pipeline(spec_path)` — execute the spec.

## Example spec
```python
# Crop a sub-box, stride it for the browser, color green.
render(subsample(region(source("/abs/heptane_302x302x302_uint8.raw"),
                        x=(0, 200), y=(0, 200)), 2),
       cmap="green")
```
Re-running an edited spec replaces the view in place. Discuss at the spec level —
change one line, re-run, look.
