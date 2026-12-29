#!/usr/bin/env python3
"""Open a cluster from the previous SmaugBox RPM with the staged server."""

import argparse
from copy import copy
import tempfile
from pathlib import Path

from validate import Cluster, check_limits, fingerprint, fixtures, insert, nearest, require


# Exercise the old and new representations on opposite sides of each boundary.
LEGACY = (
    ("small", "vector", 3, "vector_l2_ops", "<->"),
    ("v", "vector", 2000, "vector_l2_ops", "<->"),
    ("h", "halfvec", 4000, "halfvec_l2_ops", "<->"),
    ("b", "bit", 64000, "bit_hamming_ops", "<~>"),
)
WIDE = (
    ("v_first", "vector", 2001, "vector_l2_ops", "<->"),
    ("h_first", "halfvec", 4001, "halfvec_l2_ops", "<->"),
    ("b_first", "bit", 64001, "bit_hamming_ops", "<~>"),
    ("b_overflow", "bit", 65536, "bit_hamming_ops", "<~>"),
    ("cosine", "vector", 4096, "vector_cosine_ops", "<=>"),
    ("v_max", "vector", 8000, "vector_l2_ops", "<->"),
    ("h_max", "halfvec", 16000, "halfvec_l2_ops", "<->"),
    ("b_max", "bit", 256000, "bit_hamming_ops", "<~>"),
)
GRAPH = ("wide_cosine", "vector", 4096, "vector_cosine_ops", "<=>")


def create_graph(cluster):
    """Build a populated inline cosine graph and append after index creation."""
    cluster.query("""
        CREATE TABLE wide_cosine (id int PRIMARY KEY, embedding vector(4096));
        ALTER TABLE wide_cosine ALTER COLUMN embedding SET STORAGE PLAIN;
    """)
    insert(cluster, GRAPH, 1, 128)
    cluster.query("""
        CREATE INDEX hnsw_wide_cosine ON wide_cosine USING hnsw
            (embedding vector_cosine_ops) WITH (m=16, ef_construction=64);
    """)
    insert(cluster, GRAPH, 129)


def graph_snapshot(cluster, *, mutated=False):
    """Compare graph file identity, FP32 data, actual index use and neighbors."""
    graph = copy(cluster)
    graph.method = "hnsw"
    node = graph.query("""
        SELECT pg_relation_filenode(indexrelid) FROM pg_index
        WHERE indexrelid='hnsw_wide_cosine'::regclass
            AND indisready AND indisvalid AND indislive;
    """)
    require(node.isdigit(), "Missing or invalid HNSW graph")
    count = graph.query("""
        SELECT count(*) FROM wide_cosine WHERE pg_column_toast_chunk_id(embedding) IS NULL;
    """)
    require(count == "129", "Expected 129 inline FP32 vectors")
    results = []
    for seed in (1, 47, 105, 129, 130 if mutated else 23):
        hits = nearest(graph, GRAPH, seed, limit=10)
        exact = nearest(graph, GRAPH, seed, limit=10, exact=True)
        require(hits[0] == seed and len(set(hits).intersection(exact)) >= 9,
                f"Incorrect HNSW cosine neighbors for seed {seed}")
        if mutated:
            require(23 not in hits, "Deleted HNSW row still visible")
        results.append(hits)
    return node, fingerprint(graph, GRAPH), results


def update_graph(cluster):
    cluster.query("DELETE FROM wide_cosine WHERE id=23;")
    cluster.query("VACUUM wide_cosine;")
    insert(cluster, GRAPH, 130)
    return graph_snapshot(cluster, mutated=True)


def create(cluster, case):
    table, kind, dims, opclass, _ = case
    cluster.query(f"CREATE TABLE {table} (id int PRIMARY KEY, embedding {kind}({dims}));")
    insert(cluster, case, 1, 8)
    cluster.query(f"SET maintenance_work_mem = '384MB'; "
                  f"CREATE INDEX ivfflat_{table} ON {table} USING ivfflat "
                  f"(embedding {opclass}) WITH (lists = 1);")
    insert(cluster, case, 9)


def snapshot(cluster, case):
    table = case[0]
    node = cluster.query(f"SELECT pg_relation_filenode('ivfflat_{table}');")
    ids = nearest(cluster, case, 9, limit=10)
    require(ids[0] == 9 and sorted(ids) == list(range(1, 10)), f"{table}: incomplete index")
    return node, fingerprint(cluster, case), ids


def mutate(cluster, case):
    table = case[0]
    insert(cluster, case, 10)
    size = f"SELECT pg_relation_size('ivfflat_{table}');"
    before = cluster.query(size)
    cluster.query(f"DELETE FROM {table} WHERE id IN (2, 4, 6);")
    cluster.query(f"VACUUM {table};")
    insert(cluster, case, 11)
    require(cluster.query(size) == before, f"{table}: VACUUM failed to make space reusable")
    ids = nearest(cluster, case, 11, limit=12)
    require(ids[0] == 11 and sorted(ids) == [1, 3, 5, 7, 8, 9, 10, 11],
            f"{table}: incorrect rows after upgrade and VACUUM")


def check_server(cluster):
    require(cluster.query("SHOW block_size;") == "32768", "Expected 32 KiB PostgreSQL")
    require(Path(cluster.query("SELECT setting FROM pg_config WHERE name = 'BINDIR';")).resolve()
            == cluster.bin, "Unexpected server installation")
    return cluster.query("SELECT system_identifier FROM pg_control_system();")


def upgrade(previous, staged, home, legacy):
    require(not previous.samefile(staged), "Expected distinct server installations")
    cases = LEGACY if legacy else LEGACY + WIDE
    with Cluster(previous, home / "original", "ivfflat") as old:
        old.initialize()
        old.start()
        system_id = check_server(old)
        fixtures(old)
        create_graph(old)
        original_graph = graph_snapshot(old)
        limits = (2000, 4000, 64000) if legacy else (8000, 16000, 256000)
        check_limits(old, *limits)
        for case in cases:
            create(old, case)
        before = {case: snapshot(old, case) for case in cases}
        print(f"Previous installation created and queried {len(cases)} IVFFlat indexes.", flush=True)

    # Reuse the same files without dumping, restoring or rebuilding the indexes.
    with Cluster(staged, home / "upgraded", "ivfflat") as new:
        new.data = old.data
        new.start()
        require(check_server(new) == system_id, "Expected the original database cluster")
        if new.query("SELECT installed_version <> default_version FROM pg_available_extensions "
                     "WHERE name = 'vector';") == "t":
            new.query("ALTER EXTENSION vector UPDATE;")
        check_limits(new, 8000, 16000, 256000)
        require(graph_snapshot(new) == original_graph, "Upgrade changed the 4096D cosine HNSW graph")
        for case in cases:
            require(snapshot(new, case) == before[case], f"{case[0]}: upgrade changed index or data")
        for case in LEGACY + WIDE:
            if case not in before:
                create(new, case)
                snapshot(new, case)
            mutate(new, case)
        updated_graph = update_graph(new)
        require(updated_graph[0] == original_graph[0], "HNSW filenode changed unexpectedly")
        new.stop()
        new.start()
        require(graph_snapshot(new, mutated=True) == updated_graph,
                "Restart changed the updated HNSW graph")
        for case in LEGACY + WIDE:
            require(nearest(new, case, 11) == [11], f"{case[0]}: lost row after restart")
    print(f"Upgrade passed: {len(cases)} original IVFFlat indexes survived without REINDEX. "
          "All 12 boundary, cosine and maximum cases passed insert, VACUUM, reuse and restart.",
          flush=True)
    print("4096D FP32 cosine HNSW preserved its filenode, bytes and neighbors through upgrade. "
          "Delete, VACUUM, append and restart passed.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous_bin", type=Path)
    parser.add_argument("staged_bin", type=Path)
    parser.add_argument("--legacy", action="store_true", help="previous RPM predates wide IVFFlat")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="smaugbox-upgrade-", dir="/tmp") as directory:
        upgrade(args.previous_bin.resolve(), args.staged_bin.resolve(), Path(directory), args.legacy)


if __name__ == "__main__":
    main()
