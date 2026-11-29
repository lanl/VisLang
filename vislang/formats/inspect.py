"""Inspect a data file and return its metadata as a DatasetInfo.

Two layers, mirroring the planner's site split (planner._plan_remote /
_plan_local):

  inspect_file(path)   — the LOCAL primitive. Dispatch lives in adapters.py: the
                         registry picks the adapter that recognizes the file.
                         Unknown formats raise (NeedsAdapterError, surfaced by the
                         MCP `inspect` tool). Always called with a path local to
                         the machine it runs on — the planner and the remote
                         reducer (vislang_exec) call it directly.

  inspect_source(uri)  — the SITE-AWARE entry for the authoring tools (inspect /
                         estimate_render_cost). A local path goes straight to
                         inspect_file; a remote URI (ssh:// or user@host:) is
                         inspected NEXT TO THE DATA — schema shipped back, no bulk
                         transfer — via `vislang_exec.py --inspect`, falling back
                         to a whole-file fetch when there is no live session.

inspect also resolves the spatial-coordinate variables (`info.positions`),
auto-detected from the variable names. Pass positions=('x','y','z') to override.
"""

import os
import re
import sys

from vislang.formats.dataset_info import DatasetInfo
from vislang.formats.schema import Schema, Variable
from vislang.formats.adapters import (get_adapter, detect_positions,  # noqa: F401
                      UnsupportedFormatError, NeedsAdapterError)

# scheme:// or user@host:  — matches planner._REMOTE.
_REMOTE = re.compile(r"^[a-z][a-z0-9+.-]*://|^[^/\s]+@[^/\s]+:")


def is_remote(uri):
    """True if uri names a remote source (ssh:// or user@host:)."""
    return bool(_REMOTE.match(uri))


def inspect_file(filepath, positions=None):
    """LOCAL primitive: read one on-disk file's metadata into a DatasetInfo.
    Stays transport-blind — remote resolution is inspect_source's job."""
    reader, schema = _inspect_with(get_adapter(filepath), filepath)
    info = DatasetInfo.from_schema(filepath, reader.name, schema)
    # Resolve which variables are spatial coordinates once, at the format
    # boundary, so render/etc. stay meaning-blind. None when there are no
    # explicit coordinate variables (e.g. a grid).
    info.positions = positions if positions is not None else _auto_positions(info)
    return info


def _inspect_with(reader, filepath):
    """(reader, its Schema of filepath). A user's reader that claimed the file
    and then failed on it hands the file to the next reader in line, with a
    warning that names it; if no other reader takes the file, its own error
    stands."""
    from vislang.formats import user_adapters
    if not user_adapters.is_user_adapter(reader):
        return reader, reader.inspect(filepath)
    try:
        return reader, as_schema(reader.inspect(filepath))
    except Exception as e:
        try:
            fallback = get_adapter(filepath, skip_user=True)
        except (NeedsAdapterError, UnsupportedFormatError):
            raise e from None
        print(f"[Sieve] adapter {reader.name!r} claimed {filepath} but failed: "
              f"{type(e).__name__}: {e}. Reading it with {fallback.name!r} instead.",
              file=sys.stderr)
        return fallback, fallback.inspect(filepath)


def as_schema(result):
    """A user reader's inspect() result as a Schema. Readers written before
    Schema existed return a DatasetInfo; it carries the same facts."""
    if isinstance(result, Schema):
        return result
    if not isinstance(result, DatasetInfo):
        raise TypeError(f"inspect() returned {type(result).__name__}, not a Schema")
    dims = result.dimensions or {}
    locations = result.variable_locations or {}
    variables = tuple(Variable(v, (result.itemsizes or {}).get(v), locations.get(v))
                      for v in result.variables)
    return Schema(variables, grid=dims.get("grid"), rows=dims.get("particles"),
                  geometry=result.geometry, attributes=dict(result.attributes or {}))


def _auto_positions(info):
    """Coordinate variables guessed from the names — but never for a grid.
    A grid's coordinates are its indices (and its geometry); a grid that
    happens to hold `vx, vy, vz` must not be taken for a point set, which
    would turn every region on it into a world-coordinate box."""
    dims = info.dimensions or {}
    if "grid" in dims and "particles" not in dims:
        return None
    return detect_positions(info.variables)


class SchemaUnavailable(Exception):
    """A remote schema could not be read WITHOUT moving bulk data, and the caller
    forbade the whole-file fallback (`allow_fetch=False`). `size` is the file's
    size in bytes when one stat could tell it (what the fetch would move)."""

    def __init__(self, message, size=None):
        super().__init__(message)
        self.size = size


def inspect_source(uri, positions=None, allow_fetch=True):
    """Site-aware inspect for the authoring tools. Local path -> inspect_file;
    remote URI -> inspected next to the data (or fetched, if no key auth).

    `allow_fetch=False` forbids the whole-file fallback: a caller that must not
    move bulk data (the `estimate` path — pricing a request cannot be allowed to
    pay for it) gets SchemaUnavailable instead of a silent multi-GB download."""
    if is_remote(uri):
        return _inspect_remote(uri, positions, allow_fetch=allow_fetch)
    return inspect_file(uri, positions=positions)


# ---------------------------------------------------------------------------
# Remote inspection (schema shipped back; no bulk data crosses the wire)
# ---------------------------------------------------------------------------
def _remote_conn(uri):
    """(connection, remote_path) for a remote uri, or (None, None) if the host
    can't be driven non-interactively (caller then falls back to a fetch)."""
    from vislang.remote.download import establish_connection, _parse_remote
    from vislang.remote.reduce import _normalize_remote
    try:
        norm = _normalize_remote(uri)
        _, _, remote_path = _parse_remote(norm)
        conn = establish_connection(norm)
    except Exception:
        return None, None
    if not conn.batch_ok:
        return None, None
    return conn, remote_path


def _run_remote_inspect(conn, remote_path):
    """Ship `vislang_exec.py --inspect` to the remote (metadata only, generic
    HDF5 names) and return its parsed meta dict, or None on failure."""
    import shlex
    from vislang.remote.download import run_remote
    from vislang.remote.reduce import _parse_meta
    from vislang.remote.hosts import remote_python, remote_repo
    py = remote_python(conn.host)
    repo = remote_repo(conn.host)
    if not repo:
        return None            # unconfigured host: caller falls back / reports
    # VISLANG_NO_BINDING=1: the remote returns the generic listing + the HDF5
    # schema tree; the binding decision is made LOCALLY, keyed by the structure-
    # only signature (filesystem-independent), so a locally-frozen binding serves
    # the remote file too.
    cmd = (f"VISLANG_NO_BINDING=1 {py} {repo}/vislang_exec.py --inspect "
           f"{shlex.quote(remote_path)}")
    _, out, _ = run_remote(conn, cmd)
    return _parse_meta(out)


def _inspect_remote(uri, positions=None, allow_fetch=True):
    conn, remote_path = _remote_conn(uri)
    if conn is None:
        if not allow_fetch:
            raise SchemaUnavailable(
                f"{uri}: no live session, so the schema can only be read by "
                f"fetching the file — refused here (nothing may be moved).")
        return _inspect_via_fetch(uri, positions)
    meta = _run_remote_inspect(conn, remote_path)
    if meta and str(meta.get("error", "")).startswith("FileNotFoundError"):
        # Not a schema problem: no copy would help, so say so plainly.
        raise FileNotFoundError(f"{remote_path}: no such file on {conn.host}")
    if not meta or not meta.get("ok") or meta.get("needs_adapter"):
        size = None
        if not allow_fetch:
            try:
                from vislang.remote.download import remote_stat
                st = remote_stat(conn, remote_path)
                size = st[0] if st else None
            except Exception:
                size = None
        # No schema (or an unrecognized format: the remote can't conform an
        # adapter without a model). Fetch the whole file so the LOCAL inspect can
        # bind/enrich or raise NeedsAdapterError against a real local copy.
        if not allow_fetch:
            why = ("the format is unrecognized remotely (an adapter must be "
                   "written against a local copy)"
                   if (meta or {}).get("needs_adapter")
                   else "the remote inspect returned no schema")
            raise SchemaUnavailable(f"{uri}: {why} — a whole-file fetch would be "
                                    f"needed, and is refused here.", size=size)
        return _inspect_via_fetch(uri, positions)
    # Inspect runs on the LOGIN NODE over plain ssh — cheap, and it needs no
    # Slurm allocation. The allocation check belongs at the reduce seam (where the
    # lowering ships to a compute node), not here.
    return _build_remote_info(uri, meta, positions)


def schema_unavailable_text(e):
    """The report for a schema that only a whole-file copy could read."""
    size = getattr(e, "size", None)
    return (f"SCHEMA UNAVAILABLE: {e}"
            + (f" The file is {size / 1024 ** 2:,.1f} MiB." if size else "")
            + " Inspecting it would copy the whole file here; inspect again with "
              "allow_fetch=True only if the user approves that copy.")


def _inspect_via_fetch(uri, positions):
    """Fallback: pull the whole file (planner._fetch_remote) and inspect locally."""
    from vislang.interpreter.planner import _fetch_remote
    return inspect_file(_fetch_remote(uri), positions=positions)


def _dims_from_json(dims):
    """JSON turns grid tuples into lists; restore tuples (region/subsample and
    the cost estimate expect a shape tuple for 'grid')."""
    return {k: (tuple(v) if isinstance(v, list) else v) for k, v in (dims or {}).items()}


def _build_remote_info(uri, meta, positions):
    """Assemble a DatasetInfo from a remote --inspect meta. For an HDF5 with a
    LOCALLY-cached binding (same schema signature) we enrich it here — zero data
    moved, since we already hold the schema tree; otherwise the generic listing
    is returned and the tree stashed for the binding offer."""
    from vislang.formats.dataset_info import DatasetInfo
    schema = meta.get("schema", {})
    info = DatasetInfo(uri, schema.get("filetype", "remote"),
                       list(schema.get("variables", [])),
                       dimensions=_dims_from_json(schema.get("dimensions", {})),
                       attributes=dict(schema.get("attributes", {}) or {}),
                       itemsizes=dict(schema.get("itemsizes", {}) or {}))

    tree = meta.get("schema_tree")
    if info.filetype == "HDF5" and tree:
        try:
            from vislang.formats import schema_binding
            binding = schema_binding.load_cached_binding(schema_binding.schema_signature(tree))
            if binding is not None:
                info = DatasetInfo.from_schema(                        # rich names
                    uri, "HDF5", schema_binding.build_schema(tree, binding))
            else:
                info._remote_schema_tree = tree                        # for the offer
        except Exception:
            pass

    if positions is not None:
        info.positions = positions
    elif not getattr(info, "positions", None):
        info.positions = _auto_positions(info)
    # Where the grid sits; a remote checkout older than this report says
    # nothing, which is not the same as "index space".
    from vislang.formats.dataset_info import geometry_from_descriptor
    info.geometry = geometry_from_descriptor(schema.get("geometry"))
    info.geometry_known = "geometry" in schema
    return info


def remote_schema_tree(uri):
    """Ship extract_schema to the remote and return the HDF5 schema tree (dict),
    or None. Used by submit_binding for a remote source: bindings are keyed by a
    structure-only signature, so verifying+freezing against the shipped tree
    locally serves the remote file with no data movement."""
    conn, remote_path = _remote_conn(uri)
    if conn is None:
        return None
    meta = _run_remote_inspect(conn, remote_path)
    return meta.get("schema_tree") if meta else None


# ---------------------------------------------------------------------------
# Timestep folders — a folder is a TIMESERIES: one file per timestep, named
# `…#N` (N is the timestep number). No classification, no model: the `#N`
# convention is assumed. These helpers are the shared primitive for the planner
# loop and the authoring listing.
# ---------------------------------------------------------------------------
_TS_TOKEN = re.compile(r"#(\d+)")


def _parse_timesteps(names):
    """[(N, name)] for the names carrying a `#N` token, sorted by the integer N.
    Dotfiles and names without the token are skipped. The parsing shared by the
    local (timestep_files) and remote (remote_timestep_files) listers."""
    out = []
    for name in names:
        if name.startswith("."):
            continue
        m = _TS_TOKEN.search(name)
        if m:
            out.append((int(m.group(1)), name))
    out.sort(key=lambda t: t[0])
    return out


def _no_timesteps_error(where):
    return ValueError(
        f"{where!r} has no timestep files: a folder source is a timeseries "
        f"and its files must be named `…#N` (N = timestep), e.g. run#8.hdf5.")


def timestep_files(dirpath):
    """[(label, path)] for a LOCAL timestep folder, sorted by the integer `#N`
    label parsed from each filename. Files with no `#N` token (and non-files) are
    skipped. Raises ValueError if the folder has none."""
    names = [n for n in sorted(os.listdir(dirpath))
             if os.path.isfile(os.path.join(dirpath, n))]
    parsed = _parse_timesteps(names)
    if not parsed:
        series = _series_subfolders(dirpath)
        if series:
            # The output of named boxes: one series per tag, one level down.
            raise ValueError(
                f"{dirpath!r} holds one timeseries per named box "
                f"({', '.join(series)}); source one of them, e.g. "
                f"source({os.path.join(dirpath, series[0])!r})")
        raise _no_timesteps_error(dirpath)
    return [(label, os.path.join(dirpath, name)) for label, name in parsed]


def _series_subfolders(dirpath):
    """Subfolders of `dirpath` that are themselves timeseries."""
    out = []
    for n in sorted(os.listdir(dirpath)):
        sub = os.path.join(dirpath, n)
        if not n.startswith(".") and os.path.isdir(sub) and _parse_timesteps(
                [m for m in os.listdir(sub) if os.path.isfile(os.path.join(sub, m))]):
            out.append(n)
    return out


def remote_is_dir(uri):
    """True if a remote uri points at a DIRECTORY (a timeseries folder), False if
    a regular file — or if the remote can't be driven non-interactively or the
    path can't be stat'd, in which case the caller treats it as a single file and
    the single-file path surfaces any real error. Metadata only (one probe).

    `-L` so a symlink TO a directory is a timeseries folder, as it is to every
    other path here (a link is a way of naming data, not a kind of data).

    This goes through `remote_probe`, which fetches type, size, mtime and the
    header hash together and caches them for the run. The folder check is the
    FIRST thing that touches a remote source, so warming that cache here makes
    the catalog's later identity lookup free instead of two more round trips."""
    from vislang.remote.download import remote_probe
    conn, remote_path = _remote_conn(uri)
    if conn is None:
        return False
    probe = remote_probe(conn, remote_path)
    return bool(probe) and "directory" in probe["kind"].lower()


def remote_timestep_files(uri):
    """[(label, remote_uri)] for a REMOTE timestep folder — the remote analog of
    timestep_files(). Lists the folder over ssh, parses each name's `#N` token,
    and rebuilds a full remote uri per timestep (the original uri + '/<name>').
    Returns None if the remote can't be driven non-interactively; raises
    ValueError if reachable but holding no `…#N` files. Metadata only — no file
    contents cross the wire."""
    import shlex
    from vislang.remote.download import run_remote
    conn, remote_path = _remote_conn(uri)
    if conn is None:
        return None
    # -1p: one entry per line, a trailing '/' on directories, so we can skip
    # subdirectories the way timestep_files' os.path.isfile filter does.
    rc, out, _ = run_remote(conn, f"ls -1p {shlex.quote(remote_path)}")
    if rc != 0:
        return None
    names = [ln for ln in out.splitlines() if ln and not ln.endswith("/")]
    parsed = _parse_timesteps(names)
    if not parsed:
        raise _no_timesteps_error(uri)
    base = uri.rstrip("/")
    return [(label, f"{base}/{name}") for label, name in parsed]


def remote_timestep_files_stat(uri):
    """[(label, remote_uri, size, mtime)] for a REMOTE timestep folder in ONE
    ssh round-trip — the stat-carrying analog of remote_timestep_files, so the
    catalog can compute each timestep's identity (size+mtime) without a probe per
    file. `find -printf` lists name/size/mtime for regular files at depth 1;
    non-`#N` names are dropped. None if unreachable; raises if no `…#N` files.

    `find -L` (not plain `find`) so a timeseries assembled from SYMLINKS is seen
    at all — bare `-type f` excludes symlinks, which made a linked folder visible
    to `inspect` (it lists names) yet empty to the reduce path. -L also makes
    `%s`/`%T@` report the TARGET's size/mtime, which is what the catalog must key
    identity on: a link's own 72 bytes and creation time say nothing about whether
    the data changed."""
    import shlex
    from vislang.remote.download import run_remote
    conn, remote_path = _remote_conn(uri)
    if conn is None:
        return None
    rc, out, _ = run_remote(
        conn, f"find -L {shlex.quote(remote_path)} -maxdepth 1 -type f "
              f"-printf '%f\\t%s\\t%T@\\n'")
    if rc != 0:
        return None
    base = uri.rstrip("/")
    rows = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        name, size, mtime = parts
        rows[name] = (int(size), int(float(mtime)))    # %T@ is a float epoch
    parsed = _parse_timesteps(list(rows))
    if not parsed:
        raise _no_timesteps_error(uri)
    return [(label, f"{base}/{name}", rows[name][0], rows[name][1])
            for label, name in parsed]


def _series_lines(labels, where):
    """The series' labels in a few words, and how to select from them."""
    from vislang.formats.series import describe_series
    text = describe_series(labels).replace("\n", "\n  ")
    return (f"  {text}\n"
            f"  select with: timesteps(source({where!r}), start, stop)  # inclusive\n"
            f"           or: timesteps(source({where!r}), [labels])     # exactly these")


def folder_listing(dirpath):
    """Plain, deterministic summary of a timestep folder for authoring: the
    timestep count/labels and the shared schema read from the first file. No
    judgment, no handshake — a folder is simply a timeseries."""
    try:
        ts = timestep_files(dirpath)
    except ValueError as e:
        return f"FOLDER {dirpath}\n  {e}"
    labels = [lab for lab, _ in ts]
    first = ts[0][1]
    head = (
        f"FOLDER {dirpath} — timeseries of {len(ts)} timestep(s)\n"
        + _series_lines(labels, dirpath) + "\n\n"
        f"  shared schema (from timestep {labels[0]}, {os.path.basename(first)}):"
    )
    try:
        body = "\n".join("    " + ln for ln in str(inspect_file(first)).splitlines())
    except NeedsAdapterError:
        body = "    (the first timestep needs an adapter — inspect it directly to write one)"
    except Exception as e:
        body = f"    (could not inspect the first timestep: {type(e).__name__}: {e})"
    return head + "\n" + body


def remote_folder_listing(uri, allow_fetch=False):
    """Remote analog of folder_listing: the timestep count/labels + the shared
    schema read from the first timestep, both over ssh (metadata only — no bulk
    data crosses the wire). Backs the MCP `inspect` tool for a remote folder."""
    try:
        ts = remote_timestep_files(uri)
    except ValueError as e:
        return f"FOLDER {uri}\n  {e}"
    if ts is None:
        return (f"FOLDER {uri}\n  (cannot list the remote folder — remote commands "
                f"needs a live session — run `sieve connect <host>`, or "
                f"inspect a local copy)")
    labels = [lab for lab, _ in ts]
    first_uri = ts[0][1]
    head = (
        f"FOLDER {uri} — remote timeseries of {len(ts)} timestep(s)\n"
        + _series_lines(labels, uri) + "\n\n"
        f"  shared schema (from timestep {labels[0]}):"
    )
    try:
        body = "\n".join("    " + ln for ln in
                         str(inspect_source(first_uri, allow_fetch=allow_fetch))
                         .splitlines())
    except SchemaUnavailable as e:
        body = "    " + schema_unavailable_text(e)
    except NeedsAdapterError:
        body = "    (the first timestep needs an adapter — inspect it directly to write one)"
    except Exception as e:
        body = f"    (could not inspect the first timestep: {type(e).__name__}: {e})"
    return head + "\n" + body
