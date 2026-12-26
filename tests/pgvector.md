# pgvector 1.0.0 regression review

The [test patch](../packaging/pgvector-32k-tests.patch) changes six SQL
fixtures, their expected outputs, and two Perl fixtures. It lives separately
from the [HNSW runtime patch](../packaging/hnsw-32k.patch).

## SQL

The HNSW cases now test success at 8,000 FP32 coordinates, 16,000 FP16
coordinates and 256,000 bits. They also check the first value above each
limit, including an expression index for binary vectors. The `halfvec`
type rejects 16,001 coordinates at table creation. The earlier FP32
binary-only hint would require more than 16,000 coordinates, beyond the
`vector` type limit.

IVFFlat caps its training sample allocation using the number of heap blocks
times PostgreSQL's maximum tuple count per page. For these x86_64 builds
that upper bound rises from 291 to 1,169 tuples per block. The one-row builds
needed the following minimum whole-MiB settings for `maintenance_work_mem`.
Each failed with one MiB less. The empty-table cases still run at 1 MiB.

| IVFFlat test | 8 KiB fixture | 32 KiB fixture |
|---|---:|---:|
| `vector(2000)` | 5 MiB | 12 MiB |
| `halfvec(4000)` | 6 MiB | 13 MiB |
| `bit(64000)` | 29 MiB | 35 MiB |

## TAP

- `017_hnsw_planning.pl` keeps all 19 scan assertions. With the original
  10,000 rows and 50 categories, requesting 45 rows out of 200 matches
  preserves sequential scans for selective filters and the expected HNSW,
  bitmap and partial-index plans. Limits 40, 45 and 50 passed the local
  planner checks. A limit of 35 missed the sequential scans and 60 lost
  the partial-index scan.
- `019_storage.pl` sizes each FP32 payload at half a database page. On 32 KiB
  PostgreSQL, the original three 1,024D vectors fit inline. Three 4,096D
  vectors use TOAST successfully and exceed the row limit under PLAIN storage.
  The original error and exit-status assertions still apply.

## Build checks

The runner discovers all upstream `test/sql/*.sql` and `test/t/*.pl` files.
It runs `pg_regress` in a fresh cluster per SQL suite. TAP uses `prove`,
the matching PostgreSQL source tree's Perl helpers, and temporary clusters.
Review changed fixtures, failures and count changes on upstream upgrades.
