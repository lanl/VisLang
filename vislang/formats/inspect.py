"""Inspect a data file and return its metadata as a SourceInfo.

Two layers, mirroring the planner's site split (planner._plan_remote /
_plan_local):

  inspect_file(path)   — the LOCAL primitive. Dispatch lives in adapters/: the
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

from vislang.formats.source_info import SourceInfo
from vislang.formats.reader_check import as_schema
from vislang.formats.adapters import get_adapter, UnsupportedFormatError, NeedsAdapterError

# scheme:// or user@host:
_REMOTE = re.compile(r"^[a-z][a-z0-9+.-]*://|^[^/\s]+@[^/\s]+:")


def is_remote(uri):
    """True if uri names a remote source (ssh:// or user@host:)."""
    return bool(_REMOTE.match(uri))


def inspect_file(filepath, positions=None, reader=None):
    """LOCAL primitive: read one on-disk file's metadata into a SourceInfo.
    Stays transport-blind — remote resolution is inspect_source's job.

    `reader` names the reader to use (readers.resolve: a name, a key, or a
    trusted reader file); without one, the ladder picks."""
    if reader is not None:
        adapter = _named_reader(reader, filepath)
        schema = as_schema(adapter.inspect(filepath))
    else:
        adapter, schema = _inspect_with_ladder(filepath)
    info = SourceInfo.from_schema(filepath, adapter.name, schema)
    # Resolve which variables are spatial coordinates once, at the format
    # boundary, so render/etc. stay meaning-blind. None when there are no
    # explicit coordinate variables (e.g. a grid).
    info.positions = positions if positions is not None else _auto_positions(info)
    return info


def _named_reader(reader, filepath):
    """The reader a source names, for `filepath`: asked whether it claims the
    file only in passing — naming a reader is how a file it would not claim
    gets read."""
    from vislang.formats import readers
    cls = readers.resolve(reader)
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"File not found: {filepath}")
    return cls()


def _inspect_with_ladder(filepath):
    """(reader, its Schema of filepath), from the first reader on the ladder
    that claims the file. A reader from the ledger that claimed the file and
    then failed on it hands the file to the next one in line, with a warning
    that names it; if no other reader takes the file, its own error stands."""
    from vislang.formats import readers
    skip, first_error = [], None
    while True:
        try:
            reader = get_adapter(filepath, skip=skip)
        except (NeedsAdapterError, UnsupportedFormatError):
            if first_error is not None:
                raise first_error from None
            raise
        if not readers.is_ledger_reader(reader):
            return reader, reader.inspect(filepath)
        try:
            return reader, as_schema(reader.inspect(filepath))
        except Exception as e:
            first_error = first_error or e
            skip.append(type(reader))
            print(f"[Sieve] reader {reader.name!r} claimed {filepath} but failed: "
                  f"{type(e).__name__}: {e}. Asking the next reader.", file=sys.stderr)


def _auto_positions(info):
    """Coordinate variables guessed from the names — but never for a grid.
    A grid's coordinates are its indices (and its geometry); a grid that
    happens to hold `vx, vy, vz` must not be taken for a point set, which
    would turn every region on it into a world-coordinate box."""
    if info.grid is not None and info.rows is None:
        return None
    return detect_positions(info.variables)


def detect_positions(variables):
    """Best-effort ('x','y','z') coordinate variable names from a list of names.

    Returns a 3-tuple or None (no confident match). Works on names alone, so
    `inspect` can resolve it without reading data. Format-blind.
    """
    keys = list(variables)
    if 'x' in keys and 'y' in keys and 'z' in keys:
        return ('x', 'y', 'z')

    lower = {k.lower(): k for k in keys}
    if 'x' in lower and 'y' in lower and 'z' in lower:
        return (lower['x'], lower['y'], lower['z'])

    for px, py, pz in [('X', 'Y', 'Z'), ('pos_x', 'pos_y', 'pos_z'),
                       ('position_x', 'position_y', 'position_z'), ('px', 'py', 'pz')]:
        if px in keys and py in keys and pz in keys:
            return (px, py, pz)

    xs = [k for k in keys if 'x' in k.lower()]
    ys = [k for k in keys if 'y' in k.lower()]
    zs = [k for k in keys if 'z' in k.lower()]
    if len(xs) == len(ys) == len(zs) == 1:
        return (xs[0], ys[0], zs[0])

    return None


class SchemaUnavailable(Exception):
    """A remote schema could not be read WITHOUT moving bulk data, and the caller
    forbade the whole-file fallback (`allow_fetch=False`). `size` is the file's
    size in bytes when one stat could tell it (what the fetch would move)."""

    def __init__(self, message, size=None):
        super().__init__(message)
        self.size = size


def inspect_source(uri, positions=None, allow_fetch=True, reader=None):
    """Site-aware inspect for the authoring tools. Local path -> inspect_file;
    remote URI -> inspected next to the data (or fetched, if no key auth).

    `allow_fetch=False` forbids the whole-file fallback: a caller that must not
    move bulk data (the `estimate` path — pricing a request cannot be allowed to
    pay for it) gets SchemaUnavailable instead of a silent multi-GB download."""
    if is_remote(uri):
        return _inspect_remote(uri, positions, allow_fetch=allow_fetch, reader=reader)
    return inspect_file(uri, positions=positions, reader=reader)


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


def _run_remote_inspect(conn, remote_path, reader=None):
    """Ship `vislang_exec.py --inspect` to the remote (metadata only, generic
    HDF5 names) and return its parsed meta dict, or None on failure. The
    caller's trusted readers go with it (remote/ship.py), and `reader`, when
    a source names one, is passed by key."""
    import shlex
    from vislang.formats import readers
    from vislang.remote.download import run_remote
    from vislang.remote.reduce import _parse_meta
    from vislang.remote.hosts import remote_python, remote_repo
    from vislang.remote.ship import reader_flags
    py = remote_python(conn.host)
    repo = remote_repo(conn.host)
    if not repo:
        return None            # unconfigured host: caller falls back / reports
    pin = readers.pin_key(reader)
    flags = reader_flags(conn, pin, run_remote)
    if pin is not None:
        flags += f" --reader {shlex.quote(pin)}"
    # VISLANG_NO_BINDING=1: the remote returns the generic listing + the HDF5
    # schema tree; the binding decision is made LOCALLY, keyed by the structure-
    # only signature (filesystem-independent), so a locally-frozen binding serves
    # the remote file too.
    cmd = (f"VISLANG_NO_BINDING=1 {py} {repo}/vislang_exec.py{flags} --inspect "
           f"{shlex.quote(remote_path)}")
    _, out, _ = run_remote(conn, cmd)
    return _parse_meta(out)


def _inspect_remote(uri, positions=None, allow_fetch=True, reader=None):
    conn, remote_path = _remote_conn(uri)
    if conn is None:
        if not allow_fetch:
            raise SchemaUnavailable(
                f"{uri}: no live session, so the schema can only be read by "
                f"fetching the file — refused here (nothing may be moved).")
        return _inspect_via_fetch(uri, positions, reader)
    meta = _run_remote_inspect(conn, remote_path, reader)
    if meta and str(meta.get("error", "")).startswith("FileNotFoundError"):
        # Not a schema problem: no copy would help, so say so plainly.
        raise FileNotFoundError(f"{remote_path}: no such file on {conn.host}")
    if not meta or not meta.get("ok") or meta.get("needs_adapter"):
        # No schema (or an unrecognized format: the remote can't conform an
        # adapter without a model). Fetch the whole file so the LOCAL inspect can
        # bind/enrich or raise NeedsAdapterError against a real local copy.
        if allow_fetch:
            return _inspect_via_fetch(uri, positions, reader)
        why = ("the format is unrecognized remotely (an adapter must be "
               "written against a local copy)"
               if (meta or {}).get("needs_adapter")
               else "the remote inspect returned no schema")
        raise SchemaUnavailable(f"{uri}: {why} — a whole-file fetch would be "
                                f"needed, and is refused here.",
                                size=_remote_size(conn, remote_path))
    # Inspect runs on the LOGIN NODE over plain ssh — cheap, and it needs no
    # Slurm allocation. The allocation check belongs at the reduce seam (where the
    # lowering ships to a compute node), not here.
    return _build_remote_info(uri, meta, positions)


def _remote_size(conn, remote_path):
    """The remote file's size in bytes, or None when one stat cannot tell."""
    try:
        from vislang.remote.download import remote_stat
        st = remote_stat(conn, remote_path)
        return st[0] if st else None
    except Exception:
        return None


def schema_unavailable_text(e):
    """The report for a schema that only a whole-file copy could read."""
    return (f"SCHEMA UNAVAILABLE: {e}"
            + (f" The file is {e.size / 1024 ** 2:,.1f} MiB." if e.size else "")
            + " Inspecting it would copy the whole file here; inspect again with "
              "allow_fetch=True only if the user approves that copy.")


def _inspect_via_fetch(uri, positions, reader=None):
    """Fallback: pull the whole file (planner._fetch_remote) and inspect locally."""
    from vislang.interpreter.planner import _fetch_remote
    return inspect_file(_fetch_remote(uri), positions=positions, reader=reader)


def _build_remote_info(uri, meta, positions):
    """Assemble a SourceInfo from a remote --inspect meta. For an HDF5 with a
    LOCALLY-cached binding (same schema signature) we enrich it here — zero data
    moved, since we already hold the schema tree; otherwise the generic listing
    is returned and the tree kept for the binding offer."""
    info = SourceInfo.from_wire(uri, meta.get("schema", {}))
    tree = meta.get("schema_tree")
    if info.reader == "HDF5" and tree:
        try:
            from vislang.formats import schema_binding
            binding = schema_binding.load_cached_binding(schema_binding.schema_signature(tree))
            if binding is not None:
                bound = SourceInfo.from_schema(                        # rich names
                    uri, "HDF5", schema_binding.build_schema(tree, binding))
                bound.geometry, bound.geometry_known = info.geometry, info.geometry_known
                info = bound
            else:
                info.schema_tree = tree                                # for the offer
        except Exception:
            pass
    info.positions = positions if positions is not None else _auto_positions(info)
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


def folder_listing(dirpath, reader=None):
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
    return head + "\n" + _first_schema_lines(lambda: inspect_file(first, reader=reader))


def remote_folder_listing(uri, allow_fetch=False, reader=None):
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
    return head + "\n" + _first_schema_lines(
        lambda: inspect_source(first_uri, allow_fetch=allow_fetch, reader=reader))


def _first_schema_lines(inspect_first):
    """The first timestep's schema, indented under a folder listing — or why
    `inspect_first()` could not give it."""
    try:
        return "\n".join("    " + ln for ln in str(inspect_first()).splitlines())
    except SchemaUnavailable as e:
        return "    " + schema_unavailable_text(e)
    except NeedsAdapterError:
        return "    (the first timestep needs an adapter — inspect it directly to write one)"
    except Exception as e:
        return f"    (could not inspect the first timestep: {type(e).__name__}: {e})"
