# Reference recovery drill

Use a private local POSIX parent directory. Keep the archive private and encrypted at rest. It contains user records including password verifiers, personal content and proposal history. Checksums detect damage and do not authenticate an archive. Restore only from a trusted source.

From the checkout with the application stopped, run the following with your own new paths. The standalone operator takes the instance lock. The embedded Archive.backup API can run online with the matching engine and root. It reserves the SQLite writer, takes the SQLite backup and pins referenced immutable files with hard links, then releases the gate before cleanup and archive writing.

```sh
export PYTHONPATH=examples/reference-app/src
uv run python -m reference_app.operator doctor ./original
uv run python -m reference_app.operator backup ./original --archive ./private.zip
uv run python -m reference_app.operator restore ./fresh --archive ./private.zip
uv run python -m reference_app.operator doctor ./fresh
```

Use unique archive filenames. Keep the previous image, volume and last verified backup until the fresh copy passes authentication, search, media and proposal checks. Reserve space for a database copy, vacuum and the entire stored archive. A full disk aborts publication. Operators own retention. Never overwrite a running instance. On interruption before promotion the destination is absent. After promotion verify the new directory before starting it. Roll back by returning to the untouched original with the corresponding old application version.

The reference adapter requires schema 0007_media, clears jobs, sessions, idempotency and credentials, and rebuilds FTS. Reissue credentials after login. Existing agent proposals with a missing original credential must be refiled. Other consumers supply their own sanitization and schema policy. Archive v1 assumes joinery_assets, caps database size at 512 MiB and total payload at 2 GiB, with up to 20,000 distinct immutable media blobs. It does not include arbitrary files, environment settings or the setup handoff.

The offline doctor also refuses maintenance markers and verifies each referenced media digest and length. Snapshot generation compares logical sizes to pinned bytes. The archive clamps out-of-range ZIP dates for legacy media without changing blob content. Recovery tests interleave committed source changes and garbage collection after pinning, restore into a separate directory, then reopen the newer original.
