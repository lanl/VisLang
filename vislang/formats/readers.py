"""Readers beyond Sieve's own, and the ledger that trusts them.

A reader is one `.py` file defining one FormatAdapter subclass, whoever wrote
it. Sieve's own readers (adapters/) ship with the package and are trusted as
part of it. Any other reader runs only when the sha256 of its file is in the
ledger, which it reaches one of two ways:

    sieve adapter add FILE            the user vouches for it       origin "user"
    submit_adapter(DATA, code)        it passed reader_check.check  origin "model"
                                      against the file it was written for

The ledger keeps a copy of each trusted file under its own hash,
`<readers_dir>/<sha256>.py`, and `ledger.json` lists them. The copy is what
runs, so editing the file you added changes nothing until you add it again,
which trusts the new hash in place of the old one. Names are what inspect,
save and provenance call a format, so they stay unique: a reader may not take
a built-in's name, and adding one under a name already listed replaces it (a
model's reader never replaces the user's).

When a source names no reader, `adapters.get_adapter` asks, in order:
    1. the user's readers, in the order they were added
    2. Sieve's own readers (adapters.REGISTRY)
    3. the model's readers
`source(uri, reader=...)` names one instead: a built-in's name, a trusted
reader's name, its key (`sha256:<hex>`), or the path of a reader file, which
runs only if its hash is trusted. A spec cannot get past the ledger by naming
a file.

On a remote host the caller's ledger stands in for the host's own: the caller
ships the trusted files a run needs (remote/reduce.ship_readers), and the
executor trusts exactly those, by hash (use_shipped).
"""

import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass

from vislang.formats import reader_check
from vislang.runtime.paths import legacy_adapters_dir, readers_dir

LEDGER = "ledger.json"
KEY_PREFIX = "sha256:"
ORIGINS = ("user", "model")          # the order their readers are listed in
TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "adapter_templates")
TEMPLATES = ("basic", "hdf5")


class UntrustedReader(ValueError):
    """A reader was named whose file is not in the ledger."""


class ReaderRejected(ValueError):
    """A reader failed the check. `steps` is the check's [(ok, message)]."""

    def __init__(self, steps):
        self.steps = steps
        super().__init__(next((m for ok, m in steps if not ok), "rejected"))


@dataclass(frozen=True)
class Entry:
    """One trusted reader: its format name, its file's hash, who vouched for it
    (`origin`), and a line saying where it came from."""
    name: str
    sha256: str
    origin: str
    added: str = ""
    note: str = ""

    @property
    def key(self):
        return KEY_PREFIX + self.sha256


def file_sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _builtins():
    from vislang.formats.adapters import REGISTRY
    return REGISTRY


def builtin(name):
    """Sieve's own reader called `name` (any case), or None."""
    low = str(name).lower()
    return next((c for c in _builtins() if c.name.lower() == low), None)


# ---------------------------------------------------------------------------
# The ledger on disk — or, on a remote executor, the readers the caller shipped
# ---------------------------------------------------------------------------
_shipped = None          # {"dir": path, "entries": [Entry]} on a remote executor
_loaded = {}             # sha256 -> class, imported once per process
_errors = []             # (entry, reason) for listed readers that would not load


def _folder():
    return _shipped["dir"] if _shipped is not None else readers_dir()


def _stored(sha):
    return os.path.join(_folder(), f"{sha}.py")


def entries():
    """The trusted readers, the user's first, each origin in the order added."""
    if _shipped is not None:
        return list(_shipped["entries"])
    path = os.path.join(readers_dir(), LEDGER)
    if not os.path.exists(path):
        _migrate_legacy()
        if not os.path.exists(path):
            return []
    with open(path, encoding="utf-8") as f:
        rows = [Entry(**r) for r in json.load(f).get("readers", [])]
    return sorted(rows, key=lambda e: ORIGINS.index(e.origin))


def _write(rows):
    folder = readers_dir()
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "readers": [asdict(e) for e in rows]}, f, indent=2)
    os.replace(tmp, os.path.join(folder, LEDGER))
    keep = {e.sha256 for e in rows}
    for name in os.listdir(folder):              # copies nothing lists any more
        stem, ext = os.path.splitext(name)
        if ext == ".py" and re.fullmatch(r"[0-9a-f]{64}", stem) and stem not in keep:
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass


def load(sha):
    """The reader class whose file has hash `sha`, imported from the stored
    copy, which must still hash to `sha`."""
    if sha in _loaded:
        return _loaded[sha]
    path = _stored(sha)
    try:
        with open(path, "rb") as f:
            code = f.read()
    except OSError:
        raise UntrustedReader(f"no stored copy of reader {KEY_PREFIX}{sha[:12]}… "
                              f"in {_folder()}") from None
    if hashlib.sha256(code).hexdigest() != sha:
        raise UntrustedReader(f"{path} no longer matches its hash; it was changed "
                              f"after it was trusted. Add the reader again.")
    cls = reader_check.module_class(path, f"sieve_reader_{sha[:16]}")
    cls._sieve_sha256 = sha
    _loaded[sha] = cls
    return cls


def _loaded_entries(origin):
    out = []
    for e in entries():
        if e.origin != origin:
            continue
        try:
            out.append(load(e.sha256))
        except Exception as err:
            if all(x[0] != e for x in _errors):
                _errors.append((e, str(err)))
                print(f"[Sieve] skipping reader {e.name!r}: {err}", file=sys.stderr)
    return out


def first():
    """The user's readers: asked before Sieve's own."""
    return _loaded_entries("user")


def last():
    """The model's readers: asked after Sieve's own."""
    return _loaded_entries("model")


def load_errors():
    """[(Entry, reason)] for listed readers that would not load."""
    first(), last()
    return list(_errors)


def is_ledger_reader(adapter):
    cls = adapter if isinstance(adapter, type) else type(adapter)
    return getattr(cls, "_sieve_sha256", None) is not None


def origin_of(adapter):
    cls = adapter if isinstance(adapter, type) else type(adapter)
    sha = getattr(cls, "_sieve_sha256", None)
    if sha is None:
        return "built-in"
    e = next((e for e in entries() if e.sha256 == sha), None)
    return {"user": "yours", "model": "model-written"}.get(e.origin if e else "", "shipped")


# ---------------------------------------------------------------------------
# Naming a reader
# ---------------------------------------------------------------------------
def resolve(spec):
    """The trusted reader class `spec` names: a built-in's name, a trusted
    reader's name or key (`sha256:<hex>`), or the path of a reader file whose
    hash is trusted. Raises UntrustedReader for a file the ledger does not
    list, ValueError for a name nothing has."""
    text = str(spec).strip()
    found = builtin(text)
    if found is not None:
        return found
    rows = entries()
    if text.startswith(KEY_PREFIX):
        sha = text[len(KEY_PREFIX):]
        if any(e.sha256 == sha for e in rows) or (
                _shipped is not None and os.path.exists(_stored(sha))):
            return load(sha)
        raise UntrustedReader(f"no trusted reader has the key {text}")
    for e in rows:
        if e.name == text:
            return load(e.sha256)
    for cls in _loaded.values():                  # one a shipped plan named by key
        if cls.name == text:
            return cls
    if os.sep in text or text.endswith(".py"):
        path = os.path.abspath(os.path.expanduser(text))
        if not os.path.isfile(path):
            raise ValueError(f"no reader file {path}")
        sha = file_sha256(path)
        if any(e.sha256 == sha for e in rows):
            return load(sha)
        raise UntrustedReader(
            f"{path} is not a trusted reader: its hash is not in the ledger. If "
            f"you wrote or have read it, trust it with `sieve adapter add {text}`. "
            f"A reader the model writes is trusted through submit_adapter, which "
            f"checks it against a real file first.")
    names = [c.name for c in _builtins()] + [e.name for e in rows]
    raise ValueError(f"no reader named {text!r}; readers: {', '.join(names)}")


def by_name(name):
    """The reader class whose format name is `name`, or None. A SourceInfo
    carries the name of the reader that inspected it, so reads go back to it."""
    try:
        return resolve(name) if not str(name).startswith(KEY_PREFIX) else None
    except ValueError:
        return None


def key_of(cls):
    """How a plan names `cls` so another machine finds the same code: a
    built-in's name, or `sha256:<hex>`."""
    sha = getattr(cls, "_sieve_sha256", None)
    return cls.name if sha is None else KEY_PREFIX + sha


def pin_key(spec):
    """key_of the reader `spec` names, or None when it names none."""
    return None if spec is None else key_of(resolve(spec))


def entry_of(cls):
    """The ledger Entry of a loaded reader class, or None (a built-in)."""
    sha = getattr(cls, "_sieve_sha256", None)
    return next((e for e in entries() if e.sha256 == sha), None) if sha else None


# ---------------------------------------------------------------------------
# Trusting a reader, and taking that back
# ---------------------------------------------------------------------------
def _check_name(name):
    if builtin(name) is not None:
        raise ValueError(f"the name {name!r} is a built-in reader's; pick another "
                         f"`name`")
    if name.startswith(KEY_PREFIX) or os.sep in name:
        raise ValueError(f"{name!r} cannot be a reader's name")


def trust(path, origin, data=None, note=""):
    """Check the reader file `path` and list its hash under `origin`. With a
    `data` file, the reader must also pass reader_check.check on it (the
    model's route). Returns (Entry, replaced Entry | None, check steps).

    The bytes that are checked are the bytes stored: the file is copied under
    its hash first and imported from there."""
    if origin not in ORIGINS:
        raise ValueError(f"origin must be one of {ORIGINS}")
    with open(path, "rb") as f:
        code = f.read()
    sha = hashlib.sha256(code).hexdigest()
    folder = readers_dir()
    os.makedirs(folder, exist_ok=True)
    stored = os.path.join(folder, f"{sha}.py")
    rows = entries()
    fresh = not os.path.exists(stored)
    if fresh:
        with open(stored, "wb") as f:
            f.write(code)
    try:
        cls = reader_check.module_class(stored, f"sieve_reader_{sha[:16]}")
        _check_name(cls.name)
        steps = []
        if data is not None:
            steps = reader_check.check(cls(), data)
            if not all(ok for ok, _ in steps):
                raise ReaderRejected(steps)
        clash = [e for e in rows if e.name == cls.name and e.sha256 != sha]
        if origin == "model" and any(e.origin == "user" for e in clash):
            raise ValueError(f"{cls.name!r} is the name of one of the user's readers; "
                             f"pick another `name`")
    except BaseException:
        sys.modules.pop(f"sieve_reader_{sha[:16]}", None)
        if fresh and not any(e.sha256 == sha for e in rows):
            os.remove(stored)
        raise
    cls._sieve_sha256 = sha
    _loaded[sha] = cls
    entry = Entry(cls.name, sha, origin,
                  added=datetime.date.today().isoformat(), note=note)
    _write([e for e in rows if e.name != cls.name and e.sha256 != sha] + [entry])
    _errors.clear()
    return entry, (clash[0] if clash else None), steps


def add(path):
    """The user vouches for the reader file `path` (`sieve adapter add`)."""
    if not os.path.isfile(path):
        raise ValueError(f"no such file: {path}")
    if not path.endswith(".py"):
        raise ValueError(f"{path} is not a .py file")
    return trust(path, "user", note=f"added from {os.path.abspath(path)}")


def submit(data, code):
    """A reader the model wrote for the file `data`, trusted only if it passes
    the check on that file (`submit_adapter`)."""
    if not os.path.isfile(data):
        raise ValueError(f"no such file: {data}")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "reader.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(reader_check.strip_fences(code) + "\n")
        return trust(path, "model", data=data,
                     note=f"checked against {os.path.abspath(data)}")


def remove(name):
    """Take a reader out of the ledger, by name or key. Returns its Entry."""
    rows = entries()
    gone = [e for e in rows if name in (e.name, e.key)]
    if not gone:
        raise ValueError(f"no trusted reader named {name!r}")
    _write([e for e in rows if e not in gone])
    for e in gone:
        _loaded.pop(e.sha256, None)
    return gone[0]


def _migrate_legacy():
    """Readers that sat in the old adapters folder were trusted for being
    there; list each once, as the user's, then leave the folder alone."""
    old = legacy_adapters_dir()
    try:
        names = sorted(n for n in os.listdir(old)
                       if n.endswith(".py") and not n.startswith((".", "_")))
    except OSError:
        return
    _write([])
    for n in names:
        try:
            entry, _, _ = add(os.path.join(old, n))
            print(f"[Sieve] moved reader {entry.name!r} from {old} into the ledger",
                  file=sys.stderr)
        except Exception as e:
            print(f"[Sieve] did not move {n} from {old}: {e}", file=sys.stderr)


# ---------------------------------------------------------------------------
# On a remote executor
# ---------------------------------------------------------------------------
def use_shipped(folder, ladder):
    """Trust exactly the readers the caller shipped into `folder`, each stored
    as `<sha256>.py`, in place of this host's own ledger. `ladder` is
    [(origin, sha256)], the caller's ladder in order. Each is loaded now, so a
    file that does not match its hash fails before any data is read."""
    global _shipped
    _shipped = {"dir": folder, "entries": []}
    rows = []
    for origin, sha in ladder:
        cls = load(sha)
        rows.append(Entry(cls.name, sha, origin))
    _shipped["entries"] = rows


def parse_ladder(text):
    """[(origin, sha256)] from the executor's `--ladder user:<hex>,model:<hex>`."""
    out = []
    for item in filter(None, (text or "").split(",")):
        origin, _, sha = item.partition(":")
        if origin not in ORIGINS or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError(f"bad ladder entry {item!r}")
        out.append((origin, sha))
    return out


def format_ladder(rows=None):
    """The `--ladder` text for this machine's ledger."""
    return ",".join(f"{e.origin}:{e.sha256}" for e in (rows or entries()))


# ---------------------------------------------------------------------------
# sieve adapter new / which
# ---------------------------------------------------------------------------
def _class_name(name):
    parts = [p for p in re.split(r"[_\W]+", name) if p]
    return "".join(p[0].upper() + p[1:] for p in parts)


def new(name, base="basic", folder="."):
    """Write a starter reader `<name>.py` from a template. Returns its path."""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name or ""):
        raise ValueError("the name must start with a letter and use only "
                         "letters, digits and _")
    if base not in TEMPLATES:
        raise ValueError(f"unknown template {base!r}; choose from {', '.join(TEMPLATES)}")
    with open(os.path.join(TEMPLATES_DIR, base + ".py"), encoding="utf-8") as f:
        text = f.read()
    text = text.replace("MyFormat", _class_name(name)).replace("myformat", name.lower())
    target = os.path.join(folder, name.lower() + ".py")
    if os.path.exists(target):
        raise ValueError(f"{target} already exists")
    with open(target, "w", encoding="utf-8") as f:
        f.write(text)
    return target


def which(path):
    """Every reader in the order Sieve asks, with its answer for `path`:
    [(name, origin, answer)], answer "claims", "no" or "error: …". The first
    "claims" is the reader Sieve uses."""
    from vislang.formats.adapters import ladder, claims
    rows = []
    for cls in ladder():
        try:
            answer = "claims" if claims(cls, path, quiet=False) else "no"
        except Exception as e:
            answer = f"error: {type(e).__name__}: {e}"
        rows.append((cls.name, origin_of(cls), answer))
    return rows
