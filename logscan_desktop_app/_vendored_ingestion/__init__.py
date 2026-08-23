"""Vendored, mostly byte-for-byte copies of US-05's File Watcher
(`watcher.py`) and US-06's Parser Layer + Normalizer (`parser_layer.py`,
`normalizer.py`, `_vendored_parsers.py`), as read from their own project
packages on 2026-08-11.

Why vendored instead of importing `logscan_ingestion`/`logscan_parsing`
directly: this desktop app ships as its own standalone zip that Gal marks
as a PyCharm Sources Root independently of whatever other `logscan_*`
packages he may or may not have checked out locally. Vendoring means the
"Add Logs" drag-and-drop feature (AC per Gal 2026-08-11) works out of the
box from this zip alone, with no dependency on his local project layout.

One deliberate, disclosed deviation (added 2026-08-12, after Gal reported
Log Explorer freezing again over a file whose matching-record count kept
climbing across retries -- 155,017, then 390,172, for what should have
been one ~150,000-record file): `normalizer.py`'s
`Normalizer._normalize_one()` used to give every record a fresh
`id=str(uuid.uuid4())` -- completely random, with no relationship to the
record's actual content or position. `LogStore.insert()`
(`_vendored_storage/store.py`) has always relied on `id` being stable so
its `INSERT OR IGNORE ... WHERE id = ?` can dedupe a re-ingested file into
a safe no-op (see that method's own docstring, and
`SearchService.add_records()`'s docstring, both of which document this as
already-working behavior) -- a random id defeated that silently on every
single ingest, so re-adding the same file (which Gal reasonably did after
the app appeared stuck) never deduped, it just doubled, then tripled,
every record in the persistent database, making the real dataset -- and
therefore every subsequent operation -- larger and slower each time.
`id` is now `hashlib.sha256(f"{source}:{byte_offset}:{line_number}")` --
deterministic: the same file ingested any number of times produces the
exact same ids, so dedup actually happens the way both downstream
docstrings already claimed it did. See that line's own comment for the
full writeup.

Do not hand-edit these files further without disclosing it here the same
way. If the source packages change upstream, re-vendor them here rather
than patching the copies independently (and carry this id-determinism fix
forward, since upstream US-06 does not have it yet) -- see
`ingest_pipeline.py` for the thin wrapper that actually uses them.
"""
