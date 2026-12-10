"""
Run with:
    python tests/sieve_reference.py
"""

import sys
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np
from numpy import nan
import math

Volume = np.ndarray[tuple[int, int, int], np.dtype] # ?

@dataclass(frozen=True)
class Grid:
    fields: dict[str, Volume]
    origin: tuple[float, float, float]
    spacing: tuple[float, float, float]
    shape: tuple[int, int, int]

Dataset = Grid

if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))

Bound = float | None

def region(ds: Dataset,
           x: tuple[Bound, Bound] = (None, None),
           y: tuple[Bound,Bound] = (None, None),
           z: tuple[Bound, Bound] = (None, None)):

    if (x[0] == None): x_start = None
    else: x_start = x[0]
    if (x[1] == None): x_stop = None
    else: x_stop = x[1]

    if (y[0] == None): y_start = None
    else: y_start = y[0]
    if (y[1] == None): y_stop = None
    else: y_stop = y[1]

    if (z[0] == None): z_start = None
    else: z_start = z[0]
    if (z[1] == None): z_stop = None
    else: z_stop = z[1]

    try:
        verify_axis(x_start, x_stop, ds.origin[0], ds.spacing[0], ds.shape[0])
        verify_axis(y_start, y_stop, ds.origin[1], ds.spacing[1], ds.shape[1])
        verify_axis(z_start, z_stop, ds.origin[2], ds.spacing[2], ds.shape[2])
    except ValueError as e:
        print("Region Bound rejected: ", e)


    x_start, x_stop = convert_wc_to_ci(x_start, x_stop, ds.origin[0], ds.spacing[0], ds.shape[0])
    y_start, y_stop = convert_wc_to_ci(y_start, y_stop, ds.origin[1], ds.spacing[1], ds.shape[1])
    z_start, z_stop = convert_wc_to_ci(z_start, z_stop, ds.origin[2], ds.spacing[2], ds.shape[2])

    return Grid({field_name: array[x_start:x_stop, y_start:y_stop, z_start:z_stop] for field_name, array in ds.fields.items()},
                origin=(ds.origin[0] + x_start * ds.spacing[0],
                        ds.origin[1] + y_start * ds.spacing[1],
                        ds.origin[2] + z_start * ds.spacing[2]),
                spacing= ds.spacing,
                shape= ds.shape)

#wcPos = origin + index * spacing
def verify_axis(low: float, high:float, origin: float, spacing: float, max: int) -> bool:
    max_wc = convert_ci_to_wc(max-1, origin, spacing)
    min_wc = convert_ci_to_wc(0, origin, spacing)
    if low != None and low < min_wc:
        raise ValueError("Lower bound is less than the minimum grid value")
    if high != None and high > max_wc:
        raise ValueError("Upper bound is greater than the maximum grid value")
    if low != None and high != None and low >= high:
        raise ValueError("Invalid region bounds")


# convert cell indices to world coordinates
def convert_ci_to_wc(index, origin, spacing):
    return origin + index * spacing

# convert world coordinates to cell indices.
# float, float, float, float --> int,int
def convert_wc_to_ci(low: float, high:float, origin: float, spacing: float, max_size: int) -> tuple[int, int]:

    if low is None:
        readFrom_cell_index = 0
    else: 
        readFrom_cell_index = math.ceil((low - origin) / spacing) # Design choice 1: either use math.floor to include cell 0 when partial hit, or next cell only

    if high is None:
        readUntil_cell_index = max_size
    else: 
        readUntil_cell_index = math.floor((high - origin) / spacing + 1) # (+1) because numpy upperbound is exclusive

    readFrom_cell_index = max(0, readFrom_cell_index) #  Design Choice 2: strictly fail when negatively out of bounds
    readUntil_cell_index = min(max_size, readUntil_cell_index) # Design Choice 2: strictly fail when positively out of bounds

    return readFrom_cell_index, readUntil_cell_index


def test_convert_wc_to_ci_1():
    assert convert_wc_to_ci(None, None, 300, 0.1, 2) == (0, 2)

# low = (300.05 - 300) / 0.1 = 0.5 -> 1
# high = (300.2 - 300) / 0.1 = 2 + 1 -> 3; min(2,3) -> 2
def test_convert_wc_to_ci_2():
    assert convert_wc_to_ci(300.05, 300.2, 300, 0.1, 2) == (1, 2)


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
    spacing=(0.1, 1, 0.5),
    shape=(2,2,2)
)

def test_region_1():
    assert_grid_equal(
             region(sample_grid, x=(None, 300.005)),
             Grid(
               fields = {"temperature": np.array([[[1,2],[3,4]]], order='F')},
               origin=(300, 52.5, 80),
               spacing=(0.1, 1, 0.5),
               shape=(1,2,2)
            ))

def test_region_2():
    assert_grid_equal(
             region(sample_grid, x=(300.005, None)),
             Grid(
               fields = {"temperature": np.array([[[5,6],[7,8]]], order='F')},
               origin=(300.1, 52.5, 80),
               spacing=(0.1, 1, 0.5),
               shape=(1,2,2)
            ))

def test_region_3():
    assert_grid_equal(
             region(sample_grid, x=(300.05, None), y=(None, 53.0), z=(80.2, 80.5)),
             Grid(
               fields = {"temperature": np.array([[[6]]], order='F')},
               origin=(300.1, 52.5, 80.5),
               spacing=(0.1, 1, 0.5),
               shape=(1,1,1)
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
