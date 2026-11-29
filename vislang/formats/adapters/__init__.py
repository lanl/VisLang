"""Readers, and the trust ladder that picks one for a file.

Each reader (one module per format here; the contract is base.FormatAdapter)
knows how to recognize its format, inspect a file into a Schema, and read the
part of an array a ReadRequest asks for (schema.py holds both types). Only
formats with a trusted, installed library live here. A file no reader takes
raises NeedsAdapterError — nothing guesses at a byte layout.

The ladder, in the order get_adapter asks:
    1. readers the user wrote (user_adapters.py), each by its own can_handle
    2. these readers (REGISTRY)
    3. readers the session model wrote and a conformance run froze (llm_adapter.py)
    4. otherwise NeedsAdapterError, carrying the evidence a model needs to write one
"""

import os

from vislang.formats.adapters.base import (FormatAdapter, NeedsAdapterError,  # noqa: F401
                                           UnsupportedFormatError)
from vislang.formats.adapters.fits import AstropyAdapter
from vislang.formats.adapters.genericio import GenericIOAdapter
from vislang.formats.adapters.hdf5 import HDF5Adapter
from vislang.formats.adapters.netcdf import NetCDFAdapter
from vislang.formats.adapters.npz import NpzAdapter
from vislang.formats.adapters.raw import RawAdapter
from vislang.formats.adapters.vtk import VTKAdapter
from vislang.formats.adapters.yt import YTAdapter


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
# yt first: it recognizes most simulation formats (incl. sim-HDF5 like AREPO/
# Gadget/SWIFT) and reads them with proper fields/units. The specific magic-byte
# adapters below are the fallback for files yt does not claim (plain HDF5,
# observational FITS, GenericIO).
#
# VTK sits BEFORE HDF5 on purpose: a .vtkhdf file is HDF5 underneath, and
# HDF5Adapter.can_handle matches that magic regardless of extension, so with the
# other order every .vtkhdf would be read as an anonymous HDF5 tree. VTKAdapter
# only claims an HDF5-magic file when it actually has a /VTKHDF root group, so
# putting it first costs plain HDF5 files nothing.
REGISTRY = [YTAdapter, VTKAdapter, HDF5Adapter, NetCDFAdapter, AstropyAdapter,
            GenericIOAdapter, NpzAdapter, RawAdapter]

_BY_NAME = {a.name: a for a in REGISTRY}

# Tier-1 adapters learned at runtime (LLM-generated, then frozen). These are
# instances, keyed by the format name they report.
_GENERATED = []
_GENERATED_BY_NAME = {}
_generated_cache_loaded = False


def register_generated_adapter(adapter):
    """Add a learned adapter so future files route to it as Tier 0."""
    if adapter.name not in _GENERATED_BY_NAME:
        _GENERATED.append(adapter)
        _GENERATED_BY_NAME[adapter.name] = adapter


def _llm_module():
    """The Tier-1 module (llm_adapter), imported lazily to avoid a circular
    import (llm_adapter imports from adapters). None only if it fails to import.
    No API/dspy dependency anymore — it holds the evidence gatherer, the
    conformance harness, and the frozen-adapter loader."""
    try:
        from vislang.formats import llm_adapter
        return llm_adapter
    except Exception:
        return None


def _ensure_generated_loaded():
    """Register previously-frozen generated adapters from disk, once. No LLM."""
    global _generated_cache_loaded
    if _generated_cache_loaded:
        return
    _generated_cache_loaded = True
    mod = _llm_module()
    if mod is not None:
        try:
            mod.load_cached_adapters()
        except Exception:
            pass


def _user_adapters():
    """Readers the user wrote, in the order they are asked (user_adapters.py,
    imported lazily: it imports FormatAdapter from here)."""
    from vislang.formats import user_adapters
    return user_adapters.installed()


def _claims(adapter, filepath):
    """A reader's answer to "is this file yours?". A user reader whose check
    raises has not claimed the file; `sieve adapter which` shows the error."""
    try:
        return bool(adapter.can_handle(filepath))
    except Exception:
        return False


def get_adapter(filepath, skip_user=False):
    """Return an adapter for filepath.

    User readers first (`sieve adapter add`), each deciding by its own
    can_handle; then Tier 0: registered readers (yt, VTK, HDF5, netCDF-3, FITS,
    GenericIO, npz, and size-checked raw volumes); then Tier 1: a frozen,
    verified generated adapter. `skip_user` is the fallback when a user reader
    claimed the file and then failed on it. Raises NeedsAdapterError if nothing
    can read it.
    """
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"File not found: {filepath}")
    if os.path.isdir(filepath):
        raise UnsupportedFormatError(
            f"{filepath!r} is a directory. A folder source is a timeseries handled "
            f"per-timestep by the planner; a single file is expected here.")

    # The user's own readers — asked before Sieve's, so a reader written for a
    # kind of file gets it. Whether it takes the file is its can_handle's call.
    if not skip_user:
        for adapter_cls in _user_adapters():
            if _claims(adapter_cls, filepath):
                return adapter_cls()

    # Tier 0 — yt first, then the specific magic-byte readers
    for adapter_cls in REGISTRY:
        if adapter_cls.can_handle(filepath):
            return adapter_cls()

    # Tier 1 — adapters already learned and frozen (no model call)
    _ensure_generated_loaded()
    for adapter in _GENERATED:
        if adapter.can_handle(filepath):
            return adapter

    # Nothing recognized it. We do NOT call a model from inside get_adapter —
    # that would need a synchronous LLM here, and the run path has no model in
    # the loop. Instead gather format evidence and raise NeedsAdapterError; the
    # MCP `inspect` tool surfaces it to the session model, which writes a reader
    # and submits it via `submit_adapter` (llm_adapter.conform_and_freeze).
    mod = _llm_module()
    evidence = None
    if mod is not None:
        try:
            evidence = mod.gather_adapter_evidence(filepath)
        except Exception:
            evidence = None
    raise NeedsAdapterError(filepath, evidence)


def _adapter_for_name(name):
    """The adapter (class or generated instance) whose name a SourceInfo
    carries as its filetype, or None."""
    adapter = _BY_NAME.get(name)
    if adapter is not None:
        return adapter
    for adapter_cls in _user_adapters():
        if adapter_cls.name == name:
            return adapter_cls
    _ensure_generated_loaded()
    return _GENERATED_BY_NAME.get(name)


def adapter_capabilities(dataset_info):
    """{flag: bool} for the adapter behind a SourceInfo — lets the planner
    report/decide pushdown without instantiating a reader."""
    found = _adapter_for_name(dataset_info.filetype)
    cls = (found if isinstance(found, type) else type(found)) if found is not None \
        else FormatAdapter
    caps = {"strided_read": getattr(cls, 'supports_strided_read', False),
            "column_pushdown": getattr(cls, 'supports_column_pushdown', False),
            "fast_axis": getattr(cls, 'fast_axis', None)}
    per_file = getattr(cls, 'capabilities_for', None)   # flags that depend on the file
    if per_file is not None:
        caps.update(per_file(dataset_info))
    return caps


def get_adapter_for_info(dataset_info):
    """Return the adapter that produced a given SourceInfo (route load back)."""
    found = _adapter_for_name(dataset_info.filetype)
    if found is not None:
        return found() if isinstance(found, type) else found
    raise UnsupportedFormatError(
        f"No adapter for filetype {dataset_info.filetype!r}")
