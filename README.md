# SmaugBox

SmaugBox packages PGDG PostgreSQL 19 and pgvector for RHEL 10 x86_64. The
PostgreSQL build uses 32 KiB data pages. Both HNSW and IVFFlat support
8,000 FP32 coordinates, 16,000 FP16 coordinates, and 256,000 bits.

- [COPR project and build logs](https://copr.fedorainfracloud.org/coprs/mheiss/smaugbox/)
- [Exact PGDG source RPM names and SHA-256 digests](packaging/sources.json)
- [HNSW limit patch](packaging/hnsw-32k.patch)
- [IVFFlat storage patch](packaging/ivfflat-32k.patch) and [boundary tests](packaging/ivfflat-32k-tests.patch)

## Packaging

One `smaugbox19` RPM bundles the server, client tools, and extension, so they
are installed and updated together. The build reuses the PostgreSQL tarball and
patches and the pgvector tarball from the original PGDG RHEL 10 source RPMs.
The package has its own RPM name, prefix, service, and data directory. It uses
a focused spec for the bundled build and compiles pgvector with the staged
PostgreSQL installation's `pg_config` and headers.

On an RPM build host with Python 3, RPM build tools, cpio, and GnuPG, assemble
the source RPM with:

```sh
python3 packaging/sources.py srpm --outdir build
```

The script checks the PGDG signing key, each RPM signature, and each pinned
checksum. COPR uses the same command through [its Makefile](.copr/Makefile).
For a binary rebuild, enable the SmaugBox COPR repository in the build
root. The previous published RPM is a build dependency for the [in-place
upgrade test](tests/upgrade.py). The baseline is release
`19.0-1.pgdg3.vector1.0.0.pgdg1.3.4.el10` or later. A missing baseline
blocks the build. No existing database is used.

The in-place test creates twelve IVFFlat indexes on a wide-capable baseline
and an inline 4,096-dimensional FP32 cosine HNSW graph. It verifies the
cluster identity, unchanged index file numbers, binary vector fingerprints
and indexed neighbors on the new server before any writes. It also deletes
rows, runs VACUUM, appends vectors and checks results after a second restart.
Run it locally against two separate installations as an unprivileged user.

```sh
python3 -B tests/upgrade.py /path/to/previous/bin /path/to/candidate/bin
```

For the last baseline without wide IVFFlat, release `.3.4`, supply
`--legacy` to create only the four ordinary IVFFlat indexes on that server.
The HNSW graph is tested on both baselines.

The RPM `%check` phase runs the upgrade, [complete PostgreSQL core schedule](tests/postgresql.md)
and [pgvector SQL and TAP suites](tests/pgvector.md) against the staged
installation. The [regression runner](tests/regress.sh) requires at least
243 core tests, 14 pgvector SQL tests and 1,272 TAP assertions in 48 files.
The [pgvector acceptance suite](tests/validate.py) then exercises both index
methods in separate clusters. It uses synthetic
4,096-dimensional FP32 vectors and all three maximum dimensions, checks index
plans and recall, performs concurrent inserts, vacuum and reindex, and verifies
crash recovery and a physical restore. For both methods, COPR also requires a
logical restore to [an 8 KiB PostgreSQL and pgvector build](tests/build-stock.sh)
from fresh copies of the same upstream archives. These unpatched test
binaries stay outside the RPM.

[The GitHub workflow](.github/workflows/copr.yml) checks the PGDG feeds daily
for compatible new source RPMs, commits new verified pins, and submits the
exact Git commit to the RHEL 10 x86_64 COPR target. Changes to the packaging and
test files also trigger a build. A maintainer can rerun a build from GitHub
Actions when needed. The workflow uses a project build hook stored in the
`SMAUGBOX_COPR_WEBHOOK` Actions secret.
After 45 days of inactivity, a successful source check records an empty commit
to keep the public schedule active. COPR rebuilds only when build inputs change
or a maintainer requests a rebuild.

## Install and recover

The package binaries live in `/usr/lib64/smaugbox/pgsql-19/bin`.
The optional `smaugbox19.service` expects a fresh cluster at
`/var/lib/pgsql/smaugbox19/data` and uses port 5433 and the Unix socket directory
`/run/smaugbox19`. Initialize it explicitly under the `postgres` account with
`initdb --auth-local=peer --auth-host=scram-sha-256` before starting the service.

Use compatible SmaugBox binaries for physical backup and recovery. Before
downgrading to a build without wide IVFFlat support, drop the affected
indexes while the current binaries are still installed. Keep the table data.

### Logical restore to 8 KiB PostgreSQL 19

The test stores `public.embeddings.embedding` as `vector(4096)` with
`STORAGE PLAIN` on 32 KiB PostgreSQL. That 16,392-byte value fits inline.
The physical restore keeps that layout. A logical dump also preserves the
column's storage setting, which prevents loading it on 8 KiB pages.

1. Prepare an empty target with compatible pgvector available. Exclude only
   unsupported HNSW and IVFFlat index definitions from the archive list.
2. Restore `--section=pre-data` and check that the embedding table is empty.
3. Before loading rows on the 8 KiB target, run
   `ALTER TABLE public.embeddings ALTER COLUMN embedding SET STORAGE EXTERNAL;`.
4. Restore `--section=data`, then `--section=post-data` with the filtered
   list. Check the primary keys, vector bytes and exact search results.

The test also checks the physical location of every 4,096D value with
`pg_column_toast_chunk_id`. Run the check locally with two disposable
installations using the following command.

```sh
python3 tests/validate.py /path/to/smaugbox/bin --stock-bin /path/to/stock-pg19/bin
```

Run the test as an unprivileged user. It creates private temporary clusters
and uses Unix sockets with TCP disabled. For a local test with actual model
output, pass `--nemotron-json /path/to/embeddings.json`. Supply an array of
at least two distinct 4096D embeddings from synthetic text. The test verifies
FP32 bytes and compares indexed and exact neighbors through recovery.
Keep this input outside the checkout.

### Check a running database

Run the [read-only readiness probe](runtime/check.py) from a trusted checkout
with Python 3 and the matching `psql`. Select the database with libpq settings
such as `PGHOST`, `PGPORT`, `PGDATABASE` and `PGUSER`. Use peer authentication
or a protected password file. The role needs catalog access and permission
to use pgvector in `public`. No table reads or administrative rights are
required.

```sh
python3 runtime/check.py --psql /usr/lib64/smaugbox/pgsql-19/bin/psql
python3 runtime/check.py --column public.embeddings.embedding
python3 runtime/check.py --stock --column public.embeddings.embedding
```

The default profile expects a writable PostgreSQL 19 primary with UTF8,
checksums, fsync, full page writes, local commit durability, 32 KiB pages
and pgvector 1.0.0. The probe evaluates cosine distance on a synthetic 4,096D
vector and checks the HNSW cosine operator class. With `--column`, it also
requires a permanent logged table, a `vector(4096)` column with `PLAIN`
storage and at least one valid cosine HNSW index on that column. Use simple
lowercase identifiers. Partial indexes count, so verify their predicate
coverage separately. On a stock 8 KiB exact-search target, `--stock`
expects `EXTERNAL` and skips the index requirement.

The JSON result contains check names and settings. Exit status 0 indicates
success, 1 indicates a configuration mismatch and 2 indicates a failed
probe or invalid command line. The probe suppresses connection diagnostics.
It does not build an index, inspect data bytes, verify grants on user tables
or establish backup integrity. Run the acceptance suite to exercise these
build and recovery paths. To test the probe itself, use two disposable
installations as an unprivileged user.

```sh
python3 -B runtime/test_check.py /path/to/smaugbox/bin /path/to/stock-pg19/bin
```
