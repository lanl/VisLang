"""
Run with:
    python tests/sieve_reference.py
"""

import sys
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np
from numpy import nan



Volume = np.ndarray[tuple[int, int, int], np.dtype] # ?

@dataclass(frozen=True)
class Grid:
    fields: dict[str, Volume]
    origin: tuple[float, float, float]
    spacing: tuple[float, float, float]

Dataset = Grid

if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))

Bound = float | None

def region(ds: Dataset,
           x: tuple[Bound, Bound] = (None, None),
           y: tuple[Bound,Bound] = (None, None),
           z: tuple[Bound, Bound] = (None, None)):

    x_start, x_stop = convert_wc_to_ci(x[0],x[1], ds.origin, ds.spacing)
    y_start, y_stop = convert_wc_to_ci(y[0],y[1], ds.origin, ds.spacing)
    z_start, z_stop = convert_wc_to_ci(z[0],z[1], ds.origin, ds.spacing)

    return Grid({field_name: array[x_start:x_stop, y_start:y_stop, z_start:z_stop] for field_name, array in ds.fields.items()})

# convert world indices to cell indices.
# def convert_wc_to_ci(x: tuple[Bound, Bound] = (None, None),
#                      y: tuple[Bound,Bound] = (None, None),
#                      z: tuple[Bound, Bound] = (None, None)):
#   
#     return None

# convert world indices to cell indices.
def convert_wc_to_ci(low,high,origin,spacing):

    if low is None: readFrom_cell_index = 0
    else: 
        readFrom_cell_index = (low - origin) / spacing

    if high is None: readUntil_cell_index = None
    else: 
        readUntil_cell_index = (high - origin) / spacing
    
    return readFrom_cell_index, readUntil_cell_index




def assert_grid_equal(actual: Grid, expected: Grid):
    assert actual.fields.keys() == expected.fields.keys()
    for field_name in expected.fields.keys():
        np.testing.assert_array_equal(actual.fields[field_name], expected.fields[field_name], strict=True, err_msg=f"field {field_name!r}")
    np.testing.assert_allclose(actual.origin, expected.origin, err_msg="origin")
    np.testing.assert_allclose(actual.spacing, expected.spacing, err_msg="spacing")


sample_grid = Grid(
    fields={"temperature": np.array([[[1,2], [3,4]], [[5,6], [7,8]]],
                                     order='F')},
    origin=(300, 52.5, 80),
    spacing=(0.1, 1, 0.5)
)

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

def test_region_3():
    assert_grid_equal(
             region(sample_grid, x=(300.05, None), y=(None, 53.0), z=(80.2, 80.5)),
             Grid(
               fields = {"temperature": np.array([[[6]]], order='F')},
               origin=(300.1, 52.5, 80.5),
               spacing=(0.1, 1, 0.5)
            ))


def subsample(ds: Dataset, x:int = 1, y:int = 1, z:int = 1):
    return Grid({field_name: array[::x, ::y, ::z] for field_name, array in ds.fields.items()})


def test_subsample_1():
    assert_grid_equal(
        subsample(sample_grid, x = 1),
        Grid(
            fields={"temperature": np.array([[[1,2], [3,4]], [[5,6], [7,8]]],
                                            order='F')},
            origin=(300, 52.5, 80),
            spacing=(0.1, 1, 0.5)
        )
    )

def test_subsample_2():
    assert_grid_equal(
        subsample(sample_grid, x = 2),
        Grid(
            fields={"temperature": np.array([[[1,2], [3,4]]],
                                            order='F')},
            origin=(300, 52.5, 80),
            spacing=(0.1, 1, 0.5)
        )
    )
