"""
Run with:
    python tests/sieve_reference.py
"""

import sys
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np
from numpy import nan



Volume = np.ndarray[tuple[int, int, int], np.dtype]

@dataclass(frozen=True)
class Grid:
    fields: dict[str, Volume]
    origin: tuple[float, float, float]
    spacing: tuple[float, float, float]

Dataset = Grid

sample_grid = Grid(
    fields={"temperature": np.array([[[1,2],[3,4]],[[5,6],[7,8]]], order='F')},
    origin=(300, 52.5, 80),
    spacing=(0.1, 1, 0.5)
)

if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))

Bound = float | None

def region(ds: Dataset,
           x: tuple[Bound, Bound] = (None, None),
           y: tuple[Bound,Bound] = (None, None),
           z: tuple[Bound, Bound] = (None, None)):
    return Grid({field_name: array[x[0]:x[1], y[0]:y[1], z[0]:z[1]] for field_name, array in ds.fields.items()})

def assert_grid_equal(actual: Grid, expected: Grid):
    assert actual.fields.keys() == expected.fields.keys()
    for field_name in expected.fields.keys():
        np.testing.assert_array_equal(actual.fields[field_name], expected.fields[field_name], strict=True, err_msg=f"field {field_name!r}")
    np.testing.assert_allclose(actual.origin, expected.origin, err_msg="origin")
    np.testing.assert_allclose(actual.spacing, expected.spacing, err_msg="spacing")
    
def test_region_1():
    assert_grid_equal(
             region(sample_grid, x=(None, 300.005)),
             Grid(
               fields = {"temperature": np.array([[[1,2],[3,4]]], order='F')},
               origin=(300, 52.5, 80),
               spacing=(0.1, 1, 0.5)
            ))

def test_region_2():
    assert_grid_equal(
             region(sample_grid, x=(300.005, None)),
             Grid(
               fields = {"temperature": np.array([[[5,6],[7,8]]], order='F')},
               origin=(300.1, 52.5, 80),
               spacing=(0.1, 1, 0.5)
            ))



def subsample(ds: Dataset, x:int = 1, y:int = 1, z:int = 1):
    return Grid({field_name: array[::x, ::y, ::z] for field_name, array in ds.fields.items()})

