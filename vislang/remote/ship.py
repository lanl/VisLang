"""Readers to the remote: the caller's trusted readers, sent by hash.

A remote run reads the file with the same readers the caller would: the
caller's ledger (formats/readers.py) stands in for the host's own. Each trusted
reader file is copied once per host per process into REMOTE_DIR as
`<sha256>.py`, in one ssh round trip that carries only the files not yet sent;
the executor is then told, with `--readers` and `--ladder`, to trust exactly
those hashes in that order, and it refuses a file whose bytes do not hash to
its name. A plan names a reader it pins by key, never by path.

With an empty ledger and nothing pinned no flags are added, so a host with an
older checkout keeps working for every source Sieve's own readers take.
"""

import io
import shlex
import tarfile

from vislang.formats import readers

REMOTE_DIR = "~/.vislang/readers"
_sent = set()                     # (host, sha256) copied this process


def _pinned_sha(pin):
    if pin and str(pin).startswith(readers.KEY_PREFIX):
        return str(pin)[len(readers.KEY_PREFIX):]
    return None


def reader_flags(conn, pin, run_remote):
    """Copy the readers a remote run may use to the host and return the
    executor flags that name them ('' when there are none). `pin` is the key
    of the reader a source names (readers.pin_key), or None; `run_remote` is
    the caller's (download.run_remote)."""
    rows = readers.entries()
    shas = [e.sha256 for e in rows]
    pinned = _pinned_sha(pin)
    if pinned and pinned not in shas:
        shas.append(pinned)
    if not shas:
        return ""
    missing = [s for s in shas if (conn.host, s) not in _sent]
    if missing:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for sha in missing:
                tar.add(readers._stored(sha), arcname=f"{sha}.py")
        rc, _, err = run_remote(conn, f"mkdir -p {REMOTE_DIR} && tar -xf - -C {REMOTE_DIR}",
                                stdin_bytes=buf.getvalue())
        if rc != 0:
            raise RuntimeError(f"copying readers to {conn.host} failed: "
                               f"{err.strip()[-300:]}")
        _sent.update((conn.host, s) for s in missing)
    flags = f" --readers {REMOTE_DIR}"
    ladder = readers.format_ladder(rows)
    if ladder:
        flags += f" --ladder {shlex.quote(ladder)}"
    return flags
