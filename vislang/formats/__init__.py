"""The format boundary: files in, `SourceInfo` out.

This is the only layer that knows what a file format is. A reader reports a
`Schema` and is handed a `ReadRequest` (schema.py); inspect turns the Schema
into the `SourceInfo` everything downstream reads, format-blind.

Readers are chosen by a trust ladder, never by guessing at bytes (the order
is in adapters/__init__.py): the user's own readers, then Sieve's readers over
installed, trusted libraries (headerless raw only through a size-checked
filename convention), then readers the session model wrote — which run only
after a deterministic check against the real file — and otherwise
`NeedsAdapterError`. A reader beyond Sieve's own is one file, trusted by its
hash (readers.py); a source may name one instead of asking the ladder. See
`instructions/soundness.md`.
"""
