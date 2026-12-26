#!/usr/bin/env python3
"""Exercise a staged or installed SmaugBox build on fresh Unix-socket clusters."""

import argparse
import json
import math
import os
import select
import struct
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


CASES = (
    ("embeddings", "vector", 4096, "vector_l2_ops", "<->", 1024, 16),
    ("fp32", "vector", 8000, "vector_l2_ops", "<->", 64, 64),
    ("fp16", "halfvec", 16000, "halfvec_l2_ops", "<->", 64, 64),
    ("bit_vectors", "bit", 256000, "bit_hamming_ops", "<~>", 64, 64),
)


class Cluster:
    def __init__(self, bin_dir, home, method="hnsw"):
        self.method = method
        self.bin = bin_dir
        self.data = home / "data"
        self.socket = home / "sock"
        self.socket.mkdir(parents=True, mode=0o700)
        self.log = home / "postgres.log"
        self.connection = ["-h", str(self.socket), "-p", "5432", "-U", "postgres"]
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
        self.env["LD_LIBRARY_PATH"] = self.bin.parent.as_posix() + "/lib"
        self.env["LC_ALL"] = "C"
        self.running = False

    def run(self, tool, *args, sql=None):
        result = subprocess.run(
            [str(self.bin / tool), *args], input=sql, text=True, env=self.env,
            capture_output=True, timeout=600,
        )
        if result.returncode:
            raise RuntimeError(f"{tool} exited {result.returncode}\n{result.stdout}{result.stderr}")
        return result.stdout.strip()

    def initialize(self):
        self.run("initdb", "-D", str(self.data), "-U", "postgres",
                 "--no-locale", "--encoding=UTF8", "--auth=trust", "--data-checksums")
        with (self.data / "postgresql.conf").open("a") as config:
            config.write(
                "\nlisten_addresses = ''\nunix_socket_permissions = 0700\n"
                "fsync = on\nsynchronous_commit = on\nfull_page_writes = on\n"
                "autovacuum = off\nlogging_collector = off\n"
            )

    def start(self):
        self.run("pg_ctl", "-D", str(self.data), "-l", str(self.log),
                 "-o", f"-k {self.socket}", "-w", "start")
        self.running = True

    def stop(self, mode="fast"):
        if self.running:
            self.run("pg_ctl", "-D", str(self.data), "-m", mode, "-w", "stop")
            self.running = False

    def query(self, sql):
        return self.run("psql", *self.connection, "-d", "postgres", "-XqAt",
                        "--set", "ON_ERROR_STOP=1", sql=sql)

    def __enter__(self):
        return self

    def __exit__(self, error_type, error, traceback):
        try:
            self.stop()
        finally:
            if error is not None and self.log.exists():
                print(self.log.read_text()[-6000:], flush=True)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def value(kind, dims, seed):
    function = "fixture_bits" if kind == "bit" else "fixture_floats"
    return f"{function}({seed}, {dims})::{kind}({dims})"


def insert(cluster, case, first, last=None):
    table, kind, dims, *_ = case
    cluster.query(f"""
        INSERT INTO {table}
        SELECT id, {value(kind, dims, 'id')}
        FROM generate_series({first}, {last if last is not None else first}) AS g(id);
    """)


def scan_settings(cluster, probes=4):
    option = ("hnsw.ef_search = 1000" if cluster.method == "hnsw"
              else f"ivfflat.probes = {probes}")
    return f"SET enable_seqscan = off; SET {option};"


def ranked(cluster, case, seed, *, exact=False, limit=1, probes=4):
    table, kind, dims, _, operator, *_ = case
    settings = (
        "SET enable_indexscan = off; SET enable_bitmapscan = off;"
        if exact else scan_settings(cluster, probes)
    )
    distance = f"embedding {operator} {value(kind, dims, seed)}"
    query = f"SELECT id, {distance} AS distance FROM {table} ORDER BY distance LIMIT {limit};"
    if not exact:
        plan = json.loads(cluster.query(f"{settings} EXPLAIN (FORMAT JSON) {query}"))
        require(plan[0]["Plan"]["Plans"][0].get("Index Name") == f"{cluster.method}_{table}",
                f"Expected a {cluster.method} scan on {table}: {plan}")
    return [(int(row_id), float(distance)) for row_id, distance in
            (row.split("|") for row in cluster.query(settings + query).splitlines())]


def nearest(cluster, case, seed, **options):
    return [row_id for row_id, _ in ranked(cluster, case, seed, **options)]


def fingerprint(cluster, case):
    table, kind, *_ = case
    return cluster.query(f"""
        SELECT encode(sha256(convert_to(string_agg(
            id || ':' || encode(sha256({kind}_send(embedding)), 'hex'), ',' ORDER BY id
        ), 'UTF8')), 'hex') FROM {table};
    """)


def fixtures(cluster):
    cluster.query("""
        CREATE EXTENSION vector;
        CREATE FUNCTION fixture_floats(seed int, dims int) RETURNS real[]
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
            SELECT array_agg((hashint8(seed::bigint * 1000000 + i) % 8192) / 8192.0::real ORDER BY i)
            FROM generate_series(1, dims) AS g(i)
        $$;
        CREATE FUNCTION fixture_bits(seed int, dims int) RETURNS bit varying
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
            SELECT string_agg((hashint8(seed::bigint * 1000000 + i) & 1)::text, '' ORDER BY i)::bit varying
            FROM generate_series(1, dims) AS g(i)
        $$;
        CREATE FUNCTION expect_dimension_error(statement text, expected text) RETURNS void
        LANGUAGE plpgsql AS $$
        BEGIN
            EXECUTE statement;
            RAISE EXCEPTION 'Invalid dimensions were accepted: %', statement;
        EXCEPTION WHEN program_limit_exceeded OR invalid_parameter_value THEN
            IF strpos(SQLERRM, expected) = 0 THEN
                RAISE;
            END IF;
        END
        $$;
    """)


def check_limits(cluster, fp32, fp16, binary):
    for kind, dims, opclass in (
        ("vector", fp32, "vector_l2_ops"),
        ("halfvec", fp16, "halfvec_l2_ops"),
        ("bit", binary, "bit_hamming_ops"),
    ):
        statement = f"CREATE INDEX ON too_wide USING {cluster.method} (embedding {opclass})"
        expected = f"{dims} dimensions"
        if kind == "halfvec" and dims == 16000:
            # At 16000 the type itself enforces the same upper bound.
            statement = "CREATE TABLE too_wide (embedding halfvec(16001))"
            prefix = ""
            expected = "dimensions for type halfvec cannot exceed 16000"
        else:
            prefix = f"CREATE TEMP TABLE too_wide (embedding {kind}({dims + 1}));"
        cluster.query(f"{prefix} SELECT expect_dimension_error('{statement}', '{expected}');")


def load_embeddings(path):
    rows = json.loads(path.read_text())
    require(isinstance(rows, list) and len(rows) >= 2, "Supply at least two embeddings")
    for row in rows:
        require(isinstance(row, list) and len(row) == 4096, "Expected 4096 coordinates")
        require(all(type(x) in (float, int) and math.isfinite(x) and abs(x) <= 3.40282346e38
                    for x in row), "Expected finite FP32 coordinates")
    return rows


def insert_embeddings(cluster, rows, first_id):
    # Keep local fixture data out of command lines and the repository.
    data = "".join(f"{i}\t{json.dumps(row)}\n" for i, row in enumerate(rows, first_id))
    cluster.query("COPY embeddings (id, embedding) FROM STDIN;\n" + data + "\\.\n")


def verify_embeddings(cluster, rows, indexed=True):
    if not rows:
        return
    stored = cluster.query("""
        SELECT encode(vector_send(embedding), 'hex') FROM embeddings
        WHERE id >= 4000 ORDER BY id;
    """).splitlines()
    require(len(stored) == len(rows), "Missing Nemotron embeddings")
    for encoded, row in zip(stored, rows):
        require(bytes.fromhex(encoded) == struct.pack("!hh4096f", 4096, 0, *row),
                "Nemotron FP32 values changed")
    if indexed:
        query = """
            SELECT id FROM embeddings
            ORDER BY embedding <-> (SELECT embedding FROM embeddings WHERE id = 4000)
            LIMIT 10;
        """
        plan = cluster.query("SET enable_seqscan = off; EXPLAIN " + query)
        require(f"Index Scan using {cluster.method}_embeddings" in plan, "Missing Nemotron index scan")
        actual = cluster.query(scan_settings(cluster) + query)
        exact = cluster.query("SET enable_indexscan = off; SET enable_bitmapscan = off;" + query)
        require(actual.splitlines()[0] == "4000" and actual == exact,
                "Nemotron top 10 differed from exact search")
    print(f"Verified {len(rows)} supplied 4096D Nemotron embeddings.", flush=True)


def check_storage(cluster, mode, *, empty=False):
    """Check both the column policy and the physical location of every 4096D value."""
    policy = cluster.query("""
        SELECT attstorage FROM pg_attribute
        WHERE attrelid = 'public.embeddings'::regclass
          AND attname = 'embedding' AND NOT attisdropped AND atttypmod = 4096;
    """)
    require(policy == {"PLAIN": "p", "EXTERNAL": "e"}[mode],
            f"Expected {mode} storage for vector(4096), got {policy!r}")
    rows, toasted = map(int, cluster.query("""
        SELECT count(*), count(pg_column_toast_chunk_id(embedding))
        FROM public.embeddings;
    """).split("|"))
    if empty:
        require(rows == 0, "Storage must be configured before the data load")
    else:
        require(rows > 0 and toasted == (rows if mode == "EXTERNAL" else 0),
                f"{mode}: {toasted} of {rows} vectors stored out of line")
    return rows


def restore_8k(stock, dump, manifest, storage_sql):
    """Restore a fresh test database. pg_dump preserves PLAIN in pre-data."""
    require(stock.query("SHOW block_size;") == "8192", "Expected 8 KiB PostgreSQL")

    def restore(section):
        stock.run("pg_restore", *stock.connection, "--exit-on-error", "--section", section,
                  "-L", str(manifest), "-d", "postgres", str(dump))

    restore("pre-data")
    check_storage(stock, "PLAIN", empty=True)
    stock.query(storage_sql)
    check_storage(stock, "EXTERNAL", empty=True)
    restore("data")
    restore("post-data")
    return check_storage(stock, "EXTERNAL")


def check_lifecycle(cluster, embeddings):
    method = cluster.method
    ivf = method == "ivfflat"
    memory = "SET maintenance_work_mem = '384MB';" if ivf else ""
    for case in CASES:
        table, kind, dims, opclass, _, rows, m = case
        cluster.query(f"CREATE TABLE {table} (id integer PRIMARY KEY, embedding {kind}({dims}));")
        if table == "embeddings":
            cluster.query("ALTER TABLE public.embeddings ALTER COLUMN embedding SET STORAGE PLAIN;")
            check_storage(cluster, "PLAIN", empty=True)
        if table != "fp16":
            insert(cluster, case, 1, rows)
        if table == "embeddings" and embeddings:
            middle = len(embeddings) // 2
            insert_embeddings(cluster, embeddings[:middle], 4000)
        options = "lists = 4" if ivf else f"m = {m}, ef_construction = {2 * m}"
        parallel = ivf and table == "embeddings"
        if parallel:
            cluster.query("ALTER TABLE embeddings SET (parallel_workers = 2);")
        cluster.query(
            memory + ("SET log_min_messages = debug1;" if parallel else "") +
            f"CREATE INDEX {method}_{table} ON {table} USING {method} (embedding {opclass}) "
            f"WITH ({options});"
        )
        if parallel:
            require("using 2 parallel workers" in cluster.log.read_text(),
                    "IVFFlat parallel build did not launch two workers")
            cluster.query("ALTER TABLE embeddings RESET (parallel_workers);")
            print("IVFFlat parallel build used two workers.", flush=True)
        if table == "fp16":
            insert(cluster, case, 1, rows)
        if table == "embeddings" and embeddings:
            insert_embeddings(cluster, embeddings[middle:], 4000 + middle)
            verify_embeddings(cluster, embeddings)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda first: insert(cluster, case, first, first + 3),
                          (rows + 1, rows + 5)))
        require(nearest(cluster, case, rows + 8, probes=1) == [rows + 8], f"{table}: insert was not indexed")

        hits = 0
        seeds = (1, rows // 2, rows, rows + 8)
        for seed in seeds:
            expected, distances = zip(*ranked(cluster, case, seed, exact=True, limit=10))
            actual, indexed = zip(*ranked(cluster, case, seed, limit=10))
            if ivf:
                # All four lists are probed. Tied rows may swap IDs at rank ten.
                require(len(set(actual)) == len(expected) == 10 and indexed == distances,
                        f"{table}: indexed distances for {seed} differ from exact search")
            require(actual[0] == expected[0] == seed, f"{table}: self-match failed for {seed}")
            hits += len(set(expected) & set(actual))
        total = len(seeds) * 10
        require(hits >= total * 0.9, f"{table}: recall@10 too low ({hits}/{total})")

        cluster.query(f"DELETE FROM {table} WHERE id BETWEEN 2 AND 16;")
        cluster.query(f"UPDATE {table} SET embedding = {value(kind, dims, 100000)} WHERE id = 1;")
        cluster.query(f"VACUUM (ANALYZE) {table};")
        insert(cluster, case, 2001, 2004)
        for phase in ("vacuum", "reindex"):
            if phase == "reindex":
                cluster.query(memory + f"REINDEX INDEX {method}_{table};")
            require(nearest(cluster, case, 100000) == [1], f"{table}: updated row lost after {phase}")
            require(nearest(cluster, case, 2004) == [2004], f"{table}: new row lost after {phase}")
            require(2 not in nearest(cluster, case, 2, limit=10), f"{table}: deleted row returned")
            if table == "embeddings":
                verify_embeddings(cluster, embeddings)
        if ivf:
            print(f"IVFFlat {kind}({dims}): {total}/{total} exact ranked distances with all lists probed.",
                  flush=True)
        print(f"{method} {kind}({dims}): build, concurrent inserts, recall@10 {hits}/{total}, "
              "update, delete, vacuum, reuse and reindex passed", flush=True)


def check_recovery(cluster):
    cluster.query("CHECKPOINT;")
    with subprocess.Popen(
        [str(cluster.bin / "psql"), *cluster.connection, "-d", "postgres", "-XqAt",
         "--set", "ON_ERROR_STOP=1"], text=True, env=cluster.env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    ) as session:
        try:
            session.stdin.write("BEGIN;\n")
            for table, kind, dims, *_ in CASES:
                session.stdin.write(f"INSERT INTO {table} VALUES (3002, {value(kind, dims, 3002)});\n")
            session.stdin.write("SELECT 'written';\n")
            session.stdin.flush()
            ready, _, _ = select.select([session.stdout], [], [], 30)
            require(ready and session.stdout.readline().strip() == "written",
                    "Uncommitted writes did not reach all four indexes")

            statements = [
                f"INSERT INTO {table} VALUES (3001, {value(kind, dims, 3001)});"
                for table, kind, dims, *_ in CASES
            ]
            cluster.query("BEGIN;\n" + "\n".join(statements) + "\nCOMMIT;")
            cluster.stop("immediate")
        finally:
            session.stdin.close()
            session.wait(timeout=30)
    cluster.start()
    require("database system was interrupted" in cluster.log.read_text(), "WAL replay was not observed")
    for case in CASES:
        table = case[0]
        require(cluster.query(f"SELECT count(*) FROM {table} WHERE id = 3002;") == "0",
                f"{table}: uncommitted tuple survived")
        require(nearest(cluster, case, 3001) == [3001], f"{table}: committed insert lost")
    print("Immediate shutdown and WAL replay preserved all committed rows and indexes.", flush=True)


def check_backup(cluster, home, stock_bin, embeddings):
    rows = check_storage(cluster, "PLAIN")
    with Cluster(cluster.bin, home / "physical", cluster.method) as restored:
        cluster.run("pg_basebackup", *cluster.connection, "-D", str(restored.data),
                    "--wal-method=stream", "--checkpoint=fast")
        restored.run("pg_verifybackup", str(restored.data))
        restored.start()
        require(check_storage(restored, "PLAIN") == rows, "Physical restore changed the row count")
        verify_embeddings(restored, embeddings)
        for case in CASES:
            require(fingerprint(cluster, case) == fingerprint(restored, case), f"{case[0]}: backup changed data")
            require(nearest(restored, case, 3001) == [3001], f"{case[0]}: restored index failed")
    print("Physical base backup, checksum verification and independent recovery passed.", flush=True)

    if stock_bin is None:
        return
    dump = home / "smaugbox.dump"
    cluster.run("pg_dump", *cluster.connection, "-Fc", "-f", str(dump), "postgres")
    manifest = home / "restore.list"
    contents = cluster.run("pg_restore", "--list", str(dump)).splitlines()
    names = {f"{cluster.method}_{case[0]}" for case in CASES}
    excluded = [line for line in contents if any(f" INDEX public {name} " in line for name in names)]
    require(len(excluded) == len(names), "Unexpected number of vector indexes in dump")
    manifest.write_text("\n".join(line for line in contents if line not in excluded) + "\n")
    with Cluster(stock_bin, home / "stock", cluster.method) as stock:
        stock.initialize()
        stock.start()
        restored_rows = restore_8k(
            stock, dump, manifest,
            "ALTER TABLE public.embeddings ALTER COLUMN embedding SET STORAGE EXTERNAL;",
        )
        require(restored_rows == rows, "Logical restore changed the row count")
        require(stock.query("""
            SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid
            WHERE c.relnamespace = 'public'::regnamespace AND i.indisprimary AND i.indisvalid;
        """) == str(len(CASES)), "Missing primary keys after post-data restore")
        check_limits(stock, 2000, 4000, 64000)
        verify_embeddings(stock, embeddings, indexed=False)
        for case in CASES:
            require(fingerprint(cluster, case) == fingerprint(stock, case), f"{case[0]}: logical restore changed data")
            require(nearest(cluster, case, 3001, exact=True, limit=10) ==
                    nearest(stock, case, 3001, exact=True, limit=10), f"{case[0]}: stock exact search differs")
    print(f"{cluster.method} 32 KiB PLAIN -> 8 KiB EXTERNAL: {rows} vector(4096) rows verified. "
          "Logical restore preserved binary values, primary keys and exact search results.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bin", type=Path, help="directory containing the 32 KiB PostgreSQL executables")
    parser.add_argument("--stock-bin", type=Path, help="test logical restore to an 8 KiB PostgreSQL with pgvector")
    parser.add_argument("--nemotron-json", type=Path, help="local JSON array of 4096D embeddings from synthetic text")
    args = parser.parse_args()
    embeddings = load_embeddings(args.nemotron_json) if args.nemotron_json else []
    for method in ("hnsw", "ivfflat"):
        with tempfile.TemporaryDirectory(prefix="smaugbox-test-", dir="/tmp") as directory, \
                Cluster(args.bin.resolve(), Path(directory) / "primary", method) as cluster:
            home = Path(directory)
            cluster.initialize()
            cluster.start()
            require(cluster.query("SELECT current_setting('block_size');") == "32768", "Expected 32 KiB PostgreSQL")
            print(cluster.query("SELECT version();"), flush=True)
            fixtures(cluster)
            print("pgvector " + cluster.query("SELECT extversion FROM pg_extension WHERE extname = 'vector';"), flush=True)
            check_limits(cluster, 8000, 16000, 256000)
            print(f"{method} maximum dimension rejection passed.", flush=True)
            check_lifecycle(cluster, embeddings)
            check_recovery(cluster)
            verify_embeddings(cluster, embeddings)
            check_backup(cluster, home, args.stock_bin.resolve() if args.stock_bin else None, embeddings)


if __name__ == "__main__":
    main()
