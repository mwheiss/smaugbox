#!/usr/bin/env bash
# Build the test-only restore target from fresh, unpatched source archives.
set -euo pipefail

postgres_tar=${1:?PostgreSQL source tarball}
vector_tar=${2:?pgvector source tarball}
work=${3:?empty build directory}
jobs=${4:-2}

mkdir "$work"
work=$(cd "$work" && pwd)
prefix="$work/pgsql"
mkdir "$work/postgres" "$work/vector"
tar -xf "$postgres_tar" -C "$work/postgres" --strip-components=1
tar -xf "$vector_tar" -C "$work/vector" --strip-components=1

# Inherit the RPM compiler and linker flags as a pair. In particular, RHEL's
# linker expects the matching position-independent compiler settings.
cd "$work/postgres"
if ! ./configure --quiet --prefix="$prefix" --with-blocksize=8 \
    --without-readline --with-icu --with-lz4 --with-zstd; then
    grep -Ei 'error:|failed to|undefined reference|relocation' config.log | tail -n 15 >&2 || true
    exit 1
fi
make -s -j"$jobs"
make -s install

export PATH="$prefix/bin:$PATH"
export LD_LIBRARY_PATH="$prefix/lib"
config="$prefix/bin/pg_config"
grep -qx '#define BLCKSZ 8192' "$("$config" --includedir-server)/pg_config.h"
make -s -C "$work/vector" -j"$jobs" PG_CONFIG="$config"
make -s -C "$work/vector" PG_CONFIG="$config" install
test -f "$("$config" --pkglibdir)/vector.so"
echo "Unpatched 8 KiB restore target ready ($("$config" --version))."
