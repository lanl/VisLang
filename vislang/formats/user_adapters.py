"""Readers the user wrote by hand — a plugin is one `.py` file in one folder.

A user adapter is the same thing as a built-in reader: a `FormatAdapter`
subclass with `can_handle`, `inspect`, and `read` (or `read_array`). It lives in
`paths.user_adapters_dir()`, is asked before Sieve's own readers, and takes a
file only when its own `can_handle` says so. There is no verification gate: the
person who wrote the reader vouches for it, as they would for an edit to
`adapters.py`. (The gate stays on the model's route, `submit_adapter`.)
`sieve adapter test FILE` is the check a user runs when they want one.

    installed()            -> classes, in the order they are asked
    load_errors()          -> [(file, reason)] for files that were skipped
    check_module(path)     -> classes a file defines, or ValueError (no install)
    add(path) / remove(n)  -> install / uninstall by copying / deleting a file
    new(name, base, dir)   -> write a starter file from a template
    which(file) / test(file) -> who takes a file / does it read it right
"""

import importlib.util
import os
import re
import shutil
import sys

from vislang.formats.adapters import FormatAdapter
from vislang.formats.dataset_info import DatasetInfo
from vislang.runtime.paths import user_adapters_dir

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "adapter_templates")
TEMPLATES = ("basic", "hdf5")

# One scan per change to the folder: keyed by (file, mtime) so an `add` from
# another process is seen by a long-running server on its next lookup.
_cache = {"key": None, "classes": [], "errors": []}


def _files(folder):
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(n for n in names
                  if n.endswith(".py") and not n.startswith((".", "_")))


def _scan_key(folder):
    key = []
    for name in _files(folder):
        try:
            key.append((name, os.stat(os.path.join(folder, name)).st_mtime_ns))
        except OSError:
            pass
    return (folder, tuple(key))


def _overrides(cls, attr):
    """True if `cls` replaces FormatAdapter's own `attr`."""
    mine = getattr(cls, attr, None)
    base = getattr(FormatAdapter, attr)
    return getattr(mine, "__func__", mine) is not getattr(base, "__func__", base)


def _import(path, modname):
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod            # dataclasses & co. look themselves up here
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(modname, None)
        raise
    return mod


def check_module(path, modname=None):
    """Import `path` and return the FormatAdapter subclasses it defines, in
    definition order. Raises ValueError naming what is missing."""
    stem = os.path.splitext(os.path.basename(path))[0]
    modname = modname or f"sieve_user_adapter_{re.sub(r'\W', '_', stem)}"
    try:
        mod = _import(path, modname)
    except Exception as e:
        raise ValueError(f"could not import: {type(e).__name__}: {e}") from e
    classes = [obj for obj in vars(mod).values()
               if isinstance(obj, type) and issubclass(obj, FormatAdapter)
               and obj.__module__ == mod.__name__]
    if not classes:
        raise ValueError("defines no FormatAdapter subclass")
    for cls in classes:
        missing = [m for m in ("can_handle", "inspect") if not _overrides(cls, m)]
        if not (_overrides(cls, "read") or _overrides(cls, "read_array")):
            missing.append("read")
        if missing:
            raise ValueError(f"{cls.__name__} does not fill in {', '.join(missing)}()")
        if not isinstance(cls.name, str) or not cls.name.strip():
            raise ValueError(f"{cls.__name__} has no `name`")
        cls._sieve_source = os.path.abspath(path)
    return classes


def _reserved_names():
    """Names a user adapter may not take: the built-ins'. A DatasetInfo is routed
    back to its reader by name, so a clash would send reads to the wrong one."""
    from vislang.formats.adapters import _BY_NAME
    return set(_BY_NAME)


def _load(folder):
    classes, errors, taken = [], [], _reserved_names()
    for name in _files(folder):
        path = os.path.join(folder, name)
        try:
            found = check_module(path)
        except ValueError as e:
            errors.append((path, str(e)))
            continue
        for cls in found:
            if cls.name in taken:
                errors.append((path, f"{cls.__name__}: the name {cls.name!r} is "
                                     f"already used by another reader"))
                continue
            taken.add(cls.name)
            classes.append(cls)
    return classes, errors


def _refresh():
    folder = user_adapters_dir()
    key = _scan_key(folder)
    if key != _cache["key"]:
        classes, errors = _load(folder)
        for path, why in errors:
            print(f"[Sieve] skipping adapter {path}: {why}", file=sys.stderr)
        _cache.update(key=key, classes=classes, errors=errors)


def installed():
    """User adapter classes, in the order they are asked."""
    _refresh()
    return list(_cache["classes"])


def load_errors():
    """[(file, reason)] for adapter files that were skipped."""
    _refresh()
    return list(_cache["errors"])


def is_user_adapter(adapter):
    cls = adapter if isinstance(adapter, type) else type(adapter)
    return hasattr(cls, "_sieve_source")


def add(path):
    """Check `path` and copy it into the adapters folder (replacing a file of the
    same name). Returns (installed_path, classes). Raises ValueError if it does
    not define a usable adapter or takes a name another reader already has."""
    if not os.path.isfile(path):
        raise ValueError(f"no such file: {path}")
    if not path.endswith(".py"):
        raise ValueError(f"{path} is not a .py file")
    classes = check_module(path, modname="sieve_user_adapter_candidate")
    sys.modules.pop("sieve_user_adapter_candidate", None)
    folder = user_adapters_dir()
    target = os.path.join(folder, os.path.basename(path))
    taken = _reserved_names() | {c.name for c in installed()
                                 if c._sieve_source != os.path.abspath(target)}
    for cls in classes:
        if cls.name in taken:
            raise ValueError(f"{cls.__name__}: the name {cls.name!r} is already "
                             f"used by another reader; pick another `name`")
    os.makedirs(folder, exist_ok=True)
    if os.path.abspath(path) != os.path.abspath(target):
        shutil.copyfile(path, target)
    _cache["key"] = None
    return target, classes


def remove(name):
    """Delete the installed file named `name` (file stem or adapter name).
    Returns the deleted path. Raises ValueError if nothing matches."""
    folder = user_adapters_dir()
    stem = name[:-3] if name.endswith(".py") else name
    if stem + ".py" in _files(folder):
        path = os.path.join(folder, stem + ".py")
    else:
        match = [c._sieve_source for c in installed() if c.name == name]
        if not match:
            raise ValueError(f"no installed adapter named {name!r}")
        path = match[0]
    os.remove(path)
    _cache["key"] = None
    return path


def _class_name(name):
    parts = [p for p in re.split(r"[_\W]+", name) if p]
    return "".join(p[0].upper() + p[1:] for p in parts)


def new(name, base="basic", folder="."):
    """Write a starter adapter `<name>.py` from a template. Returns its path."""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name or ""):
        raise ValueError("the name must start with a letter and use only "
                         "letters, digits and _")
    if base not in TEMPLATES:
        raise ValueError(f"unknown template {base!r}; choose from {', '.join(TEMPLATES)}")
    with open(os.path.join(TEMPLATES_DIR, base + ".py"), encoding="utf-8") as f:
        text = f.read()
    camel = _class_name(name)
    text = text.replace("MyFormat", camel).replace("myformat", name.lower())
    target = os.path.join(folder, name.lower() + ".py")
    if os.path.exists(target):
        raise ValueError(f"{target} already exists")
    with open(target, "w", encoding="utf-8") as f:
        f.write(text)
    return target


# ---------------------------------------------------------------------------
# which / test — what a user runs to see which reader takes a file, and whether
# it reads it correctly
# ---------------------------------------------------------------------------
def _origin(adapter):
    if is_user_adapter(adapter):
        return "yours"
    from vislang.formats.adapters import _BY_NAME
    cls = adapter if isinstance(adapter, type) else type(adapter)
    return "built-in" if cls in _BY_NAME.values() else "model-written"


def which(path):
    """Every reader in the order Sieve asks, with its answer for `path`:
    [(name, origin, answer)] where answer is "claims", "no" or "error: …".
    The first "claims" is the reader Sieve uses."""
    from vislang.formats import adapters as A
    A._ensure_generated_loaded()
    rows = []
    for adapter in [*installed(), *A.REGISTRY, *A._GENERATED]:
        try:
            answer = "claims" if adapter.can_handle(path) else "no"
        except Exception as e:
            answer = f"error: {type(e).__name__}: {e}"
        rows.append((adapter.name, _origin(adapter), answer))
    return rows


def _corner(info, n):
    """A Narrowing for the first `n` cells per axis (or rows), or None when the
    data is neither a 3-D grid nor a point set."""
    from vislang.interpreter.narrowing import AxisRange, Narrowing
    dims = info.dimensions or {}
    grid = dims.get("grid")
    if grid is not None and len(grid) == 3:
        stops = tuple(min(n, int(s)) for s in grid)
        return Narrowing(grid_ranges=[AxisRange(0, s) for s in stops]), stops
    if dims.get("particles"):
        total = int(dims["particles"])
        k = min(n, total)
        return Narrowing(particle_index=slice(0, k), total_particles=total), (k,)
    return None, None


def _same(a, b):
    import numpy as np
    if a.shape != b.shape or a.dtype != b.dtype:
        return False
    nan_ok = a.dtype.kind in "fc"
    return bool(np.array_equal(a, b, equal_nan=nan_ok))


def test(path):
    """Run the reader Sieve would use on `path`: inspect it, then read a small
    corner of the first variable and check that a narrowed read returns exactly
    the same values as a wider read cut down afterwards.
    Returns (name, origin, [(ok, message)])."""
    import numpy as np
    from vislang.formats.adapters import get_adapter
    adapter = get_adapter(path)
    name, origin, steps = adapter.name, _origin(adapter), []

    try:
        info = adapter.inspect(path)
    except Exception as e:
        return name, origin, [(False, f"inspect failed: {type(e).__name__}: {e}")]
    if not isinstance(info, DatasetInfo):
        return name, origin, [(False, f"inspect returned {type(info).__name__}, "
                                      f"not a DatasetInfo")]
    if not info.variables:
        return name, origin, [(False, "inspect listed no variables")]
    steps.append((True, f"inspect: {len(info.variables)} variable(s) "
                        f"{list(info.variables)[:6]}, dimensions {info.dimensions}"))

    var = info.variables[0]
    loc = (getattr(info, "variable_locations", None) or {}).get(var, var)
    small, stops = _corner(info, 4)
    if small is None:
        steps.append((True, "read check skipped: not a 3-D grid or a point set"))
        return name, origin, steps
    wide, _ = _corner(info, 8)
    try:
        a = np.asarray(adapter.read_array(path, loc, small))
        b = np.asarray(adapter.read_array(path, loc, wide))
    except Exception as e:
        steps.append((False, f"reading {var!r} failed: {type(e).__name__}: {e}"))
        return name, origin, steps
    if a.shape != stops:
        steps.append((False, f"reading the first {stops} of {var!r} returned shape "
                             f"{a.shape}; does read() return the whole array?"))
        return name, origin, steps
    cut = b[tuple(slice(0, s) for s in stops)] if b.ndim == len(stops) else None
    if cut is None or not _same(a, cut):
        steps.append((False, f"a narrowed read of {var!r} does not match the same "
                             f"cells cut from a wider read"))
        return name, origin, steps
    steps.append((True, f"read {var!r}: corner {stops}, dtype {a.dtype}; a narrowed "
                        f"read matches a wider read cut down"))
    return name, origin, steps
