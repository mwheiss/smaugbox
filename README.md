# SmaugBox

**Custom PostgreSQL/pgvector database build for MythMail.**

Documentation-only starter, implementation not begun.

SmaugBox is the custom PostgreSQL/pgvector build and RHEL package workflow for MythMail. Investigate 32 KiB PostgreSQL pages and a minimal HNSW-specific, page-size-guarded extension to the FP32 vector dimension cap to support full-dimensional 4,096D embeddings. Validate correctness, index lifecycle, crash recovery, backup/restore and upgrades. Retain ordinary stock PostgreSQL exact search as fallback. No core modification beyond the supported page-size build option unless a verified blocker justifies a new design decision.

Scope: version-pinned source and build metadata, minimal RPM spec/patch, exact build/header compatibility, reproducible local tests and future authorized COPR release workflow. Application schemas, mail/attachment handling and search APIs belong to PostElf, not SmaugBox. Detailed P0-A and P7 tests live in MythMail's docs/implementation-plan.md and docs/validation.md.

This repository is an independently versioned component pinned as a Git submodule by the private MythMail umbrella project. Cross-component integration contracts, decisions, deployment and overall validation are maintained in MythMail. The initial session is private repository setup and planning only; do not begin code, experiments or deployment yet.
