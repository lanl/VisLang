"""MyFormat reader for Sieve.

Fill in the three methods marked FILL IN, then:
    sieve adapter add myformat.py      # install it
    sieve adapter test <your file>     # check it on a real file
"""
from vislang.formats.adapters import FormatAdapter
from vislang.formats.dataset_info import DatasetInfo


class MyFormatAdapter(FormatAdapter):
    name = "MyFormat"    # how inspect and provenance name this format; must be unique

    @classmethod
    def can_handle(cls, path):
        # FILL IN: return True only for files this reader is for.
        # Sieve asks this before its own readers, so check something inside the
        # file (a magic number, a header field, a group name), not just the
        # extension. Files you return False for go to Sieve's usual readers.
        return False

    def inspect(self, path):
        # FILL IN: describe the file without reading its data:
        # the variable names, and the shape as {"grid": (nx, ny, nz)} for a
        # volume or {"particles": n} for a point set.
        variables = ["density"]
        dimensions = {"grid": (64, 64, 64)}
        return DatasetInfo(path, self.name, variables, dimensions=dimensions)

    def read(self, path, variable):
        # FILL IN: return one variable as a full numpy array.
        # Sieve cuts it down to the region and stride the spec asks for.
        raise NotImplementedError
