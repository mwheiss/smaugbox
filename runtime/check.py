#!/usr/bin/env python3
"""Check an installed database using psql and one read-only transaction."""

import argparse
import json
import os
import re
import subprocess
import sys


PROBE = r"""
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path = pg_catalog, pg_temp;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '5s';

SELECT json_build_object(
    'server_version_num', current_setting('server_version_num')::integer,
    'block_size', current_setting('block_size')::integer,
    'encoding', current_setting('server_encoding'),
    'fsync', current_setting('fsync'),
    'full_page_writes', current_setting('full_page_writes'),
    'synchronous_commit', current_setting('synchronous_commit'),
    'data_checksums', current_setting('data_checksums'),
    'default_read_only', current_setting('default_transaction_read_only'),
    'in_recovery', pg_is_in_recovery(),
    'vector_version', (SELECT CASE WHEN extversion = '1.0.0' THEN extversion ELSE 'unsupported' END
                       FROM pg_extension WHERE extname = 'vector'
                       AND extnamespace = to_regnamespace('public'))
);

SELECT EXISTS (SELECT FROM pg_extension
               WHERE extname = 'vector' AND extnamespace = to_regnamespace('public')
               AND extversion = '1.0.0') AS can_check_vector
\gset
\if :can_check_vector
WITH sample AS (
    SELECT (ARRAY[1::real] || array_fill(0::real, ARRAY[4095]))::public.vector(4096) AS v
), cosine_class AS (
    SELECT c.oid
    FROM pg_opclass c
    JOIN pg_am m ON m.oid = c.opcmethod
    JOIN pg_depend d ON d.classid = 'pg_opclass'::regclass AND d.objid = c.oid
                    AND d.refclassid = 'pg_extension'::regclass AND d.deptype = 'e'
    JOIN pg_extension e ON e.oid = d.refobjid
    WHERE e.extname = 'vector' AND c.opcnamespace = e.extnamespace
      AND c.opcname = 'vector_cosine_ops' AND m.amname = 'hnsw'
      AND c.opcintype = 'public.vector'::regtype
), target AS (
    SELECT t.oid, a.attnum, a.attstorage
    FROM pg_class t
    JOIN pg_namespace n ON n.oid = t.relnamespace
    JOIN pg_attribute a ON a.attrelid = t.oid
    WHERE n.nspname = :'schema' AND t.relname = :'relation' AND a.attname = :'column'
      AND t.relkind = 'r' AND t.relpersistence = 'p' AND NOT a.attisdropped
      AND a.atttypid = 'public.vector'::regtype AND a.atttypmod = 4096
)
SELECT json_build_object(
    'cosine_4096', public.vector_dims(v) = 4096 AND (v OPERATOR(public.<=>) v) = 0,
    'hnsw_cosine_opclass', EXISTS (SELECT FROM cosine_class),
    'column_storage', (SELECT attstorage FROM target),
    'hnsw_cosine_indexes', (
        SELECT count(*) FROM pg_index i
        JOIN target t ON t.oid = i.indrelid AND t.attnum = i.indkey[0]
        JOIN cosine_class c ON c.oid = i.indclass[0]
        WHERE i.indisvalid AND i.indisready AND i.indislive
    )
) FROM sample;
\endif
ROLLBACK;
"""


def column_name(value):
    parts = value.split(".")
    if len(parts) != 3 or not all(re.fullmatch(r"[a-z_][a-z_0-9]{0,62}", p) for p in parts):
        raise argparse.ArgumentTypeError("expected lowercase schema.table.column")
    return parts


def parse_report(output):
    rows = [json.loads(line) for line in output.splitlines()]
    settings = {
        "server_version_num": int, "block_size": int, "encoding": str, "fsync": str,
        "full_page_writes": str, "synchronous_commit": str, "data_checksums": str,
        "default_read_only": str, "in_recovery": bool, "vector_version": (str, type(None)),
    }
    vector = {
        "cosine_4096": bool, "hnsw_cosine_opclass": bool, "column_storage": (str, type(None)),
        "hnsw_cosine_indexes": int,
    }
    if not rows or not isinstance(rows[0], dict):
        raise ValueError
    expected = [settings, vector] if rows[0].get("vector_version") == "1.0.0" else [settings]
    if len(rows) != len(expected):
        raise ValueError
    report = {}
    for row, fields in zip(rows, expected):
        if not isinstance(row, dict) or row.keys() != fields.keys():
            raise ValueError
        if not all(isinstance(row[k], t) for k, t in fields.items()):
            raise ValueError
        report.update(row)
    return report


def inspect(psql, target):
    variables = [f"--set={k}={v}" for k, v in zip(("schema", "relation", "column"), target)]
    result = subprocess.run(
        [psql, "-XwqAt", "--set=ON_ERROR_STOP=1", *variables, "-f", "-"],
        input=PROBE, capture_output=True, text=True, timeout=15, check=True,
        env={**os.environ, "PGCONNECT_TIMEOUT": "5", "PGAPPNAME": "smaugbox-check"},
    )
    return parse_report(result.stdout)


def failures(report, stock, target):
    expected = {
        "block_size": 8192 if stock else 32768,
        "encoding": "UTF8",
        "fsync": "on",
        "full_page_writes": "on",
        "data_checksums": "on",
        "default_read_only": "off",
        "in_recovery": False,
        "vector_version": "1.0.0",
        "cosine_4096": True,
    }
    if not stock:
        expected["hnsw_cosine_opclass"] = True
    if target:
        expected["column_storage"] = "e" if stock else "p"
    errors = [k for k, v in expected.items() if report.get(k) != v]
    if report.get("server_version_num", 0) // 10000 != 19:
        errors.append("server_version_num")
    if report.get("synchronous_commit") not in {"on", "local", "remote_write", "remote_apply"}:
        errors.append("synchronous_commit")
    if target and not stock and not report.get("hnsw_cosine_indexes"):
        errors.append("hnsw_cosine_indexes")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--psql", default="psql", help="path to psql (libpq environment for connection)")
    parser.add_argument("--stock", action="store_true", help="expect an 8 KiB exact-search restore")
    parser.add_argument("--column", type=column_name, metavar="SCHEMA.TABLE.COLUMN",
                        help="also check a logged 4096D column and its storage and index policy")
    args = parser.parse_args()
    try:
        report = inspect(args.psql, args.column or ("", "", ""))
    except (OSError, ValueError, subprocess.SubprocessError):
        # Connection and SQL diagnostics may contain private identifiers or credentials.
        print(json.dumps({"ok": False, "failures": ["psql"]}))
        return 2
    if not args.column:
        report.pop("column_storage", None)
        report.pop("hnsw_cosine_indexes", None)
    errors = failures(report, args.stock, args.column)
    print(json.dumps({"ok": not errors, "failures": errors, "settings": report}, sort_keys=True))
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
