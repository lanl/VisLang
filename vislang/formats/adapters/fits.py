"""FITS (observational astronomy), through astropy."""

import os

import numpy as np

from vislang.formats.adapters.base import FormatAdapter
from vislang.formats.schema import GridRequest, Schema, Variable


def _fits_field_map(hdulist):
    """Map variable name -> (hdu_index, column_name_or_None) for readable data.

    Table HDUs contribute one variable per column; image HDUs (NAXIS > 0)
    contribute one variable for the image array. Uses headers only, so it does
    not pull pixel/row data into memory.
    """
    fmap = {}
    for i, hdu in enumerate(hdulist):
        cols = getattr(hdu, 'columns', None)
        if cols is not None:  # table HDU
            for c in cols.names:
                fmap[c] = (i, c)
            continue
        if hdu.header.get('NAXIS', 0) > 0:  # image HDU with data
            name = hdu.name if (hdu.name and hdu.name != 'PRIMARY') else f"image_{i}"
            fmap[name] = (i, None)
    return fmap


class AstropyAdapter(FormatAdapter):
    name = "FITS"
    supports_strided_read = True      # memmap strided slice on 3-D images
    supports_column_pushdown = True   # per-HDU/column reads

    _EXTENSIONS = ('.fits', '.fit', '.fts')
    _MAGIC = b'SIMPLE  ='  # every FITS primary header starts here

    @classmethod
    def can_handle(cls, filepath):
        ext = os.path.splitext(filepath)[1].lower()
        if ext in cls._EXTENSIONS:
            return True
        try:
            with open(filepath, 'rb') as f:
                return f.read(len(cls._MAGIC)) == cls._MAGIC
        except OSError:
            return False

    def inspect(self, filepath):
        from astropy.io import fits

        variables = []
        attributes = {}
        grid = rows = None

        with fits.open(filepath, memmap=True) as hdul:
            fmap = _fits_field_map(hdul)
            for var, (idx, col) in fmap.items():
                hdu = hdul[idx]
                itemsize = None
                if col is None:  # image
                    shape = tuple(hdu.shape)
                    attributes[f"{var}_shape"] = shape
                    # BITPIX is the per-pixel bit width (header metadata, no read);
                    # |BITPIX|/8 is the element size in bytes.
                    bitpix = hdu.header.get('BITPIX')
                    if bitpix:
                        itemsize = abs(int(bitpix)) // 8
                    if len(shape) == 3:
                        grid = shape
                else:  # table column
                    attributes[f"{var}_length"] = hdu.header.get('NAXIS2', 0)
                # The location is (HDU index, column or None for an image).
                variables.append(Variable(var, itemsize, location=(idx, col)))

            # Table columns that all share a length are the file's rows
            table_lengths = {hdul[idx].header.get('NAXIS2', 0)
                             for (idx, col) in fmap.values() if col is not None}
            if len(table_lengths) == 1:
                rows = table_lengths.pop()

            for k in ('TELESCOP', 'INSTRUME', 'OBJECT', 'DATE-OBS'):
                if k in hdul[0].header:
                    attributes[k] = hdul[0].header[k]

        return Schema(tuple(variables), grid=grid, rows=rows, attributes=attributes)

    def read_part(self, filepath, location, request):
        from astropy.io import fits

        idx_hdu, col = location
        with fits.open(filepath, memmap=True) as hdul:
            hdu = hdul[idx_hdu]
            if col is None:  # image HDU
                data = hdu.data
                if data is None:
                    return np.asarray([])
                match request:
                    case GridRequest(box=box) if data.ndim == len(box):
                        # memmap strided slice -> only the strided planes are paged in
                        return np.asarray(data[box])
                    case _:
                        return np.asarray(data)
            return request.cut(hdu.data[col])
