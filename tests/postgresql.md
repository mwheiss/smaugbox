# PostgreSQL 19 core regression tests on 32 KiB pages

The [profile patch](../packaging/postgresql-19-regress-32k.patch) changes 20 SQL
fixtures and 29 expected-output files under `src/test/regress`. PostgreSQL
19.0's original schedule runs all 243 cases. The unmodified suite passed on
the 8 KiB control and showed the same 29 failures on pristine and PGDG 32 KiB
builds, including the installed SmaugBox RPM.

## Planner review

Larger pages change relation sizes in blocks and the costs of competing
paths. Compare each plan with the test's stated purpose. These tests need
specific paths for coverage.

| Test | Property preserved |
|---|---|
| `inherit` | More rows in the parent keep Merge Append with an index-only parent scan and a sorted child. |
| `join` | More rows in `skip_fetch` retain the bitmap heap scan inside the anti join. A local change to `random_page_cost` keeps both outer parameters in the inner index condition of the movable-qualifier test. |
| `create_index` | A local change to `seq_page_cost` retains the nested BitmapAnd and BitmapOr combination. |
| `partition_join` | More copies of the inner rows retain the parameterized BitmapAnd paths in both participating partitions. |
| `index_including_gist` | Disabling bitmap scans for one query keeps the exclusion constraint's index-only scan. |
| `partition_prune` | The mixed UNION ALL case runs serially to check the 12 removed subplans and the unpruned relation independently of worker availability. Separate parallel pruning cases still run. |

The remaining 37 changed EXPLAIN blocks have fixed expected output. The review
checked that redundant grouping keys still disappear, partial and eager
aggregation still happen, and incremental sorting, distinctness, semi/anti
joins and outer-join nullability retain their intended semantics. Predicate
tests still use the named indexes. Row security and security-barrier tests
keep the relevant filters at their required levels. Incidental scan methods,
join directions, sort methods and worker counts can differ from 8 KiB plans.

## Fixtures and updates

The SQL changes also restore TOAST, buffer pressure, sampling, tuple location
and VACUUM preconditions. For example, 7,000 bytes fit inline on 32 KiB pages.
The rewrite test uses 28,000 bytes so it can check the original external
chunk ID. The wide GiST fixture checks that the seventh entry splits the
page. Two unordered MERGE result sets now have explicit ordering.

The [RPM spec](../packaging/smaugbox19.spec) applies the patch with zero fuzz
and invokes the staged `pg_regress` in a temporary cluster. A failure prints
the regression diff in the build log. For a PostgreSQL update, compare any
changed test with the new upstream SQL, exercise the intended plan or storage
condition, then review the smallest fixture or expected-output change that
preserves it. Expected output stays under source control.
