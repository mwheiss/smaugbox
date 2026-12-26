#!/usr/bin/env python3
"""Exercise the readiness probe on disposable SmaugBox and stock installations."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from validate import Cluster, require


def probe(db, *args, status=0, **env):
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "runtime/check.py"), "--psql", str(db.bin / "psql"), *args],
        env={**db.env, "PGHOST": str(db.socket), "PGPORT": "5432", "PGDATABASE": "postgres",
             "PGUSER": "monitor", **env},
        capture_output=True, text=True, timeout=30,
    )
    require("private" not in result.stdout + result.stderr, "Diagnostics exposed connection details")
    require(result.returncode == status and not result.stderr, f"Unexpected response: {result}")
    response = json.loads(result.stdout)
    require(response["ok"] == (status == 0) and bool(response["failures"]) == (status != 0),
            "Inconsistent status")
    return response


def check(db, stock):
    db.initialize()
    db.start()
    db.query("CREATE ROLE monitor LOGIN;")
    flags = ["--stock"] if stock else []
    target = [*flags, "--column", "public.embeddings.embedding"]
    require("vector_version" in probe(db, *flags, status=1)["failures"], "Missing extension")
    db.query("""
        CREATE EXTENSION vector;
        CREATE TABLE embeddings (category int, embedding vector(4096), other vector(4096));
        ALTER TABLE embeddings ALTER COLUMN embedding SET STORAGE PLAIN;
        CREATE UNLOGGED TABLE unsafe (embedding vector(4096));
        ALTER TABLE unsafe ALTER COLUMN embedding SET STORAGE PLAIN;
    """)
    require(db.query("SELECT has_table_privilege('monitor', 'embeddings', 'SELECT')") == "f",
            "Monitor must not have table access")
    require(probe(db, *flags)["settings"]["cosine_4096"], "Missing 4096D cosine check")
    require("block_size" in probe(db, *([] if stock else ["--stock"]), status=1)["failures"],
            "Wrong page size passed")
    require("column_storage" in probe(db, *flags, "--column", "public.unsafe.embedding",
                                      status=1)["failures"], "Unlogged table passed")
    if stock:
        require("column_storage" in probe(db, *target, status=1)["failures"], "PLAIN passed at 8 KiB")
        db.query("ALTER TABLE embeddings ALTER COLUMN embedding SET STORAGE EXTERNAL;")
    else:
        db.query("""
            CREATE INDEX wrong_metric ON embeddings USING hnsw (embedding vector_l2_ops);
            CREATE INDEX wrong_column ON embeddings USING hnsw (other vector_cosine_ops);
        """)
        require(probe(db, *target, status=1)["failures"] == ["hnsw_cosine_indexes"],
                "Wrong index passed")
        db.query("""
            CREATE INDEX correct ON embeddings USING hnsw (embedding vector_cosine_ops)
            WHERE category = 1;
            ALTER TABLE embeddings ALTER COLUMN embedding SET STORAGE EXTERNAL;
        """)
        require(probe(db, *target, status=1)["failures"] == ["column_storage"],
                "EXTERNAL passed at 32 KiB")
        db.query("ALTER TABLE embeddings ALTER COLUMN embedding SET STORAGE PLAIN;")
    require(probe(db, *target)["settings"]["hnsw_cosine_indexes"] == (0 if stock else 1),
            "Incorrect cosine index count")
    for option, field in [("synchronous_commit=off", "synchronous_commit"),
                           ("default_transaction_read_only=on", "default_read_only")]:
        require(probe(db, *target, status=1, PGOPTIONS=f"-c {option}")["failures"] == [field],
                f"Expected failed check for {field}")
    require(probe(db, *target, status=2, PGUSER="private_role") ==
            {"ok": False, "failures": ["psql"]}, "Connection failure leaked diagnostics")
    db.query("REVOKE USAGE ON SCHEMA public FROM PUBLIC;")
    require(probe(db, *target, status=2)["failures"] == ["psql"], "Missing schema usage passed")
    print(f"{'8 KiB' if stock else '32 KiB'} readiness and negative controls passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("smaugbox_bin", type=Path)
    parser.add_argument("stock_bin", type=Path)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="smaugbox-check-", dir="/tmp") as directory:
        for stock, path in enumerate([options.smaugbox_bin, options.stock_bin]):
            with Cluster(path.resolve(), Path(directory) / str(stock)) as cluster:
                check(cluster, bool(stock))
