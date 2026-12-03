"""Readers, and the ladder that picks one for a file.

Each reader (one module per format here; the contract is base.FormatAdapter)
knows how to recognize its format, inspect a file into a Schema, and read the
variables a ReadRequest asks for, cut to its part (schema.py holds both types). Only
formats with a trusted, installed library live here. Readers anyone else wrote
— the user, or the session model — have the same contract and are trusted by
the hash of their file (readers.py). A file no reader takes raises
NeedsAdapterError — nothing guesses at a byte layout.

The ladder, in the order get_adapter asks:
    1. the user's readers (readers.first), each by its own can_handle
    2. these readers (REGISTRY)
    3. the model's readers (readers.last), which passed reader_check
    4. otherwise NeedsAdapterError, carrying the evidence a model needs to write one
A source that names its reader skips the ladder (inspect.inspect_file).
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

BUILTIN_BY_NAME = {a.name: a for a in REGISTRY}


def ladder():
    """Every reader, in the order get_adapter asks them."""
    from vislang.formats import readers
    return [*readers.first(), *REGISTRY, *readers.last()]


def claims(cls, filepath, quiet=True):
    """A reader's answer to "is this file yours?". A reader from the ledger is
    asked through an instance (its can_handle need not be a classmethod), and
    one whose check raises has not claimed the file; `sieve adapter which`
    shows the error (quiet=False)."""
    from vislang.formats import readers
    if not readers.is_ledger_reader(cls):
        return bool(cls.can_handle(filepath))
    try:
        return bool(cls().can_handle(filepath))
    except Exception:
        if not quiet:
            raise
        return False


def get_adapter(filepath, skip=()):
    """Return an adapter for filepath: the first reader on the ladder that
    claims it, leaving out the classes in `skip` (inspect hands a file on when
    a reader from the ledger claimed it and then failed). Raises
    NeedsAdapterError if nothing can read it.
    """
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"File not found: {filepath}")
    if os.path.isdir(filepath):
        raise UnsupportedFormatError(
            f"{filepath!r} is a directory. A folder source is a timeseries handled "
            f"per-timestep by the planner; a single file is expected here.")
    for cls in ladder():
        if cls not in skip and claims(cls, filepath):
            return cls()

    # Nothing recognized it. We do NOT call a model from here — the run path has
    # no model in the loop. Gather format evidence and raise NeedsAdapterError;
    # the MCP `inspect` tool surfaces it to the session model, which writes a
    # reader and submits it via `submit_adapter` (readers.submit).
    from vislang.formats.reader_check import gather_evidence
    try:
        evidence = gather_evidence(filepath)
    except Exception:
        evidence = None
    raise NeedsAdapterError(filepath, evidence)


def reader_class(name):
    """The reader class whose name a SourceInfo carries, or None."""
    from vislang.formats import readers
    return readers.by_name(name)


def adapter_capabilities(info):
    """{flag: value} for the reader behind a SourceInfo, so the planner can
    price and plan a read without making a reader."""
    cls = reader_class(info.reader) or FormatAdapter
    return {"strided_read": cls.supports_strided_read,
            "column_pushdown": cls.supports_column_pushdown,
            "fast_axis": cls.fast_axis,
            "slab_axis": cls.slab_axis,
            **cls.capabilities_for(info)}


def get_adapter_for_info(info):
    """The reader that inspected `info`, found by its name."""
    cls = reader_class(info.reader)
    if cls is None:
        raise UnsupportedFormatError(f"No reader named {info.reader!r}")
    return cls()
