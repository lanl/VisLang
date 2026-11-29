"""MyFormat reader for Sieve, built on its HDF5 reader.

Fill in the two methods marked FILL IN, then:
    sieve adapter add myformat.py      # install it
    sieve adapter test <your file>     # check it on a real file

Reading is inherited from Sieve's HDF5 reader, which reads only the part of
each dataset the spec asks for.
"""
import h5py

from vislang.formats.adapters import HDF5Adapter
from vislang.formats.schema import Schema, Variable


class MyFormatAdapter(HDF5Adapter):
    name = "MyFormat"    # how inspect and provenance name this format; must be unique

    @classmethod
    def can_handle(cls, path):
        # FILL IN: return True only for your files, by checking for something
        # only they contain. Every other HDF5 file goes to Sieve's HDF5 reader.
        try:
            with h5py.File(path, "r") as f:
                return "MyFormat" in f
        except OSError:
            return False

    def inspect(self, path):
        # FILL IN: name each variable and give the dataset path that holds it.
        fields = {"density": "MyFormat/density"}
        with h5py.File(path, "r") as f:
            shape = f[next(iter(fields.values()))].shape
        variables = tuple(Variable(name, location=where) for name, where in fields.items())
        if len(shape) == 3:
            return Schema(variables, grid=shape)
        return Schema(variables, rows=shape[0])
