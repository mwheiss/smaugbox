# SmaugBox

SmaugBox packages PGDG PostgreSQL 19 and pgvector for RHEL 10 x86_64. The
PostgreSQL build uses 32 KiB data pages. The pgvector HNSW limits on that build
are 8,000 FP32 coordinates, 16,000 FP16 coordinates, and 256,000 bits. IVFFlat
uses the upstream limits.

- [COPR project and build logs](https://copr.fedorainfracloud.org/coprs/mheiss/smaugbox/)
- [Exact PGDG source RPM names and SHA-256 digests](packaging/sources.json)
- [pgvector patch](packaging/hnsw-32k.patch)

## Packaging

One `smaugbox19` RPM bundles the server, client tools, and extension, so they
are installed and updated together. The build reuses the PostgreSQL tarball and
patches and the pgvector tarball from the original PGDG RHEL 10.3 source RPMs.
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
Successful builds run the [acceptance suite](tests/validate.py) in the RPM
`%check` phase. It exercises synthetic 4,096-dimensional FP32 vectors and all
three maximum dimensions, checks index plans and recall, performs concurrent
inserts, vacuum and reindex, and verifies crash recovery and a physical restore.

[The GitHub workflow](.github/workflows/copr.yml) checks the PGDG feeds daily
for compatible new source RPMs, commits new verified pins, and submits the
exact Git commit to the RHEL 10 x86_64 COPR target. Changes to the packaging and
test files also trigger a build. A maintainer can rerun a build from GitHub
Actions when needed. The workflow uses a project build hook stored in the
`SMAUGBOX_COPR_WEBHOOK` Actions secret.

## Install and recover

The package binaries live in `/usr/lib64/smaugbox/pgsql-19/bin`.
The optional `smaugbox19.service` expects a fresh cluster at
`/var/lib/pgsql/smaugbox19/data` and uses port 5433 and the Unix socket directory
`/run/smaugbox19`. Initialize it explicitly under the `postgres` account before
starting the service.

Use the SmaugBox binaries for physical backup and recovery. For a logical
restore to 8 KiB PostgreSQL 19, install compatible pgvector, omit the custom
HNSW indexes from the `pg_restore` table of contents, and use exact search
over the restored vectors. To exercise that route with disposable installations:

```sh
python3 tests/validate.py /path/to/smaugbox/bin --stock-bin /path/to/stock-pg19/bin
```

Run the test as an unprivileged user. It creates private temporary clusters
and uses Unix sockets with TCP disabled.
