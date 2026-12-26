#!/usr/bin/env bash
# Run in the PostgreSQL build tree. Both projects use the staged installation.
set -euo pipefail
shopt -s nullglob

prefix=${1:?expected the PostgreSQL installation prefix}
vector=${2:?expected the pgvector source directory}
export LC_ALL=C.UTF-8
export PATH="$prefix/bin:$PATH"
export LD_LIBRARY_PATH="$prefix/lib"
export PG_REGRESS="$prefix/lib/pgxs/src/test/regress/pg_regress"
export TEMP_CONFIG="$PWD/regress.conf"
printf 'logging_collector = off\n' > "$TEMP_CONFIG"

run_sql_suite() (
    local name=$1 input=$2 minimum=$3
    shift 3
    local output="$PWD/$name-results"
    local log="$PWD/$name-test.log"

    # pgvector's binary COPY tests use paths relative to results/ in the cwd.
    mkdir -p "$output"
    cd "$output"
    if ! "$PG_REGRESS" --bindir="$prefix/bin" \
        --inputdir="$input" --expecteddir="$input" \
        --temp-instance="$output/cluster" --temp-config="$TEMP_CONFIG" \
        --no-locale --encoding=UTF8 --max-connections=8 --max-concurrent-tests=20 \
        "$@" > "$log" 2>&1; then
        cat "$log"
        for file in "$output/regression.diffs" "$output/log/initdb.log"; do
            if [[ -s "$file" ]]; then cat "$file"; fi
        done
        exit 1
    fi
    cat "$log"
    if (( $(grep -c '^ok ' "$log") < minimum )); then
        echo "$name ran fewer than $minimum SQL tests" >&2
        exit 1
    fi
)

# regress.so is a test module built alongside PostgreSQL.
core="$PWD/src/test/regress"
run_sql_suite core "$core" 243 --dlpath="$core" --schedule="$core/parallel_schedule"

# Match pgvector's Makefile discovery, including new cases on upstream updates.
sql_files=("$vector"/test/sql/*.sql)
sql_names=("${sql_files[@]##*/}")
run_sql_suite pgvector "$vector/test" 14 --load-extension=vector "${sql_names[@]%.sql}"

tap_files=("$vector"/test/t/*.pl)
if (( ${#tap_files[@]} < 48 )); then
    echo "Expected at least 48 pgvector TAP files" >&2
    exit 1
fi

# Use PostgreSQL's own test helpers and the same binaries as pg_regress.
prove --norc --verbose -j 2 -I "$PWD/src/test/perl" "${tap_files[@]}" 2>&1 | tee pgvector-tap.log
if (( $(grep -c '^ok [0-9]' pgvector-tap.log) < 1272 )) ||
   grep -Eiq '^(ok |not ok |1\.\.0).*#[[:space:]]*(skip|todo)\b' pgvector-tap.log; then
    echo "Expected all pgvector TAP assertions to run and pass" >&2
    exit 1
fi
