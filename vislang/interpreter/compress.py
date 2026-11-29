"""compress(): error-bounded lossy compression of a Cut's variables.

Each variable is round-tripped through an in-memory HDF5 file with the SPERR
(float) or Zstd (integer) filter, and the Cut carries the decompressed values
plus a report of the ratio and error each variable got.
"""

import copy

import numpy as np


def compress(
    cut,
    variables,
    error_bound,
    mode='auto'
):
    """
    Compress HDF5 variables using SPERR (float) or Zstd (int) via hdf5plugin.
    Uses an in-memory HDF5 file — no disk I/O.

    Args:
        cut:          the Cut read from an HDF5 source
        variables:    List of variable names to compress
        error_bound:  Loss tolerance
                        'absolute': max |original - compressed|
                        'relative': max |original - compressed| / |original|
                        'precision': 16 or 32 for float16/float32 casting
        mode:         'auto' | 'absolute' | 'relative' | 'precision'

    Returns a new Cut whose .data holds the decompressed values and whose
    .compression_info reports each variable's ratio, error and method.
    """
    if cut.filetype != 'HDF5':
        raise ValueError(
            f"compress() only supports HDF5 sources, but this one is "
            f"{cut.filetype}. The compressor writes through h5py's "
            f"SPERR/Zstd filters, so the source must be HDF5 for now; narrow "
            f"with region()/subsample() instead to cut the result down.")

    if not cut.data:
        raise ValueError("compress() needs data read by a spec; there is none here.")

    variables = list(variables)

    invalid = set(variables) - set(cut.data.keys())
    if invalid:
        raise ValueError(f"Variables not found in dataset: {invalid}")

    compressed = copy.deepcopy(cut)
    compressed.compression_info = {
        'compressed': True,
        'variables': {},
        'total_original_size_mb': 0,
        'total_compressed_size_mb': 0,
    }

    for var in variables:
        original_data = cut.data[var]

        if not np.issubdtype(original_data.dtype, np.number):
            print(f"Skipping non-numeric variable: {var}")
            continue

        var_mode = _decide_error_mode(original_data) if mode == 'auto' else mode
        if mode == 'auto':
            print(f"{var}: auto-selected '{var_mode}' mode")

        compressed_data, metadata = _compress_variable(
            original_data, error_bound, var_mode, var
        )

        compressed.data[var] = compressed_data

        compressed.compression_info['variables'][var] = metadata
        compressed.compression_info['total_original_size_mb'] += metadata['original_size_mb']
        compressed.compression_info['total_compressed_size_mb'] += metadata['compressed_size_mb']

    info = compressed.compression_info
    if info['variables']:
        total_ratio = info['total_original_size_mb'] / max(info['total_compressed_size_mb'], 1e-10)
        info['total_compression_ratio'] = total_ratio
        print(f"\nCompression complete — {len(info['variables'])} variable(s), "
              f"{total_ratio:.2f}x overall  "
              f"({info['total_original_size_mb']:.1f} MB → {info['total_compressed_size_mb']:.1f} MB)")

    return compressed


def _compress_variable(data, error_bound, mode, var_name):
    """
    Compress one variable. Returns (decompressed_array, metadata).
    Uses an in-memory HDF5 file (driver='core', backing_store=False).
    """
    import h5py
    import hdf5plugin

    original_size = data.nbytes / (1024 ** 2)
    metadata = {
        'original_dtype': str(data.dtype),
        'mode': mode,
        'error_bound': error_bound,
        'original_size_mb': original_size,
        'method': None,
    }

    # Precision mode: dtype casting only, no HDF5 needed
    if mode == 'precision':
        if error_bound == 32:
            compressed = data.astype(np.float32)
            metadata['compressed_dtype'] = 'float32'
        elif error_bound == 16:
            compressed = data.astype(np.float16)
            metadata['compressed_dtype'] = 'float16'
        else:
            raise ValueError(f"precision mode requires error_bound 16 or 32, got {error_bound}")
        metadata['method'] = 'dtype_reduction'
        metadata['compressed_size_mb'] = compressed.nbytes / (1024 ** 2)
        metadata['compression_ratio'] = original_size / metadata['compressed_size_mb']
        return compressed, metadata

    # Choose filter
    if np.issubdtype(data.dtype, np.floating):
        if mode == 'absolute':
            filter_kwargs = hdf5plugin.Sperr(absolute=float(error_bound))
        elif mode == 'relative':
            filter_kwargs = hdf5plugin.Sperr(
                peak_signal_to_noise_ratio=float(_error_bound_to_psnr(error_bound))
            )
        else:
            raise ValueError(f"Invalid mode for SPERR: {mode}")
        metadata['method'] = 'SPERR'
    else:
        filter_kwargs = hdf5plugin.Zstd(clevel=5)
        metadata['method'] = 'Zstd'

    # In-memory HDF5 round-trip — no disk I/O
    with h5py.File('_', 'w', driver='core', backing_store=False) as f:
        f.create_dataset('data', data=data, **filter_kwargs)
        compressed_bytes = bytes(f.id.get_file_image())
        compressed_data = f['data'][:]

    metadata['compressed_dtype'] = str(compressed_data.dtype)
    metadata['compressed_size_mb'] = len(compressed_bytes) / (1024 ** 2)
    metadata['compression_ratio'] = original_size / max(metadata['compressed_size_mb'], 1e-10)

    abs_error = np.abs(data.astype(np.float64) - compressed_data.astype(np.float64))
    metadata['max_absolute_error'] = float(np.max(abs_error))
    if mode == 'relative':
        metadata['max_relative_error'] = float(
            np.max(abs_error / (np.abs(data.astype(np.float64)) + 1e-10))
        )

    print(f"   {var_name}: {metadata['compression_ratio']:.1f}x  "
          f"(max error: {metadata['max_absolute_error']:.2e})")

    return compressed_data, metadata


def _decide_error_mode(data):
    data_min, data_max = np.min(data), np.max(data)
    data_abs = np.abs(data)

    if data_min < 0 and data_max > 0:
        return 'absolute'
    if np.any(data_abs < 1e-10):
        return 'absolute'

    data_range = data_max - data_min
    data_magnitude = np.mean(data_abs)
    if data_magnitude > 0:
        if data_range / data_magnitude < 10:
            return 'absolute'

    return 'relative'


def _error_bound_to_psnr(relative_error_bound):
    return 20 * np.log10(1.0 / relative_error_bound)
