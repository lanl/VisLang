"""A Cut: what a spec read from one source, ready for a sink."""

from dataclasses import dataclass, field


@dataclass
class Cut:
    """The arrays a spec read from one source, and where they sit in it.

    `data` holds every array read: the output `variables`, plus a point set's
    `positions` when they were read for a region. `geometry` places a grid's
    cells in its source (formats/geometry.py describes the forms it takes).
    `attributes` are the source's own, carried so a save can write back the
    ones its format needs (GenericIO's box size, a netCDF history line).
    """
    filepath: str
    reader: str                   # the reader that read it (SourceInfo.reader)
    data: dict
    variables: list
    positions: tuple | None = None
    geometry: object = None       # formats/geometry.py
    attributes: dict = field(default_factory=dict)
    compression_info: dict | None = None    # set only by compress(): its report
