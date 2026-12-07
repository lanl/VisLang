"""
Run with:
    python tests/sieve_reference.py
"""

import sys
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np
from numpy import nan

sample_grid_data = np.array([[[1,2],[3,4]],[[5,6],[7,8]]], order='F')

Volume = np.ndarray[tuple[int, int, int], np.dtype]

@dataclass(frozen=True)
class Grid:
    fields: dict[str, Volume]

Dataset = Grid 

if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))

Bound = int | None

def region(ds: Dataset,
           x: tuple[Bound, Bound] = (None, None),
           y: tuple[Bound,Bound] = (None, None),
           z: tuple[Bound, Bound] = (None, None)):
    return Grid({field_name: array[x[0]:x[1], y[0]:y[1], z[0]:z[1]] for field_name, array in ds.fields.items()})

def subsample(ds: Dataset, x:int = 1, y:int = 1, z:int = 1):
    return Grid({field_name: array[::x, ::y, ::z] for field_name, array in ds.fields.items()})
