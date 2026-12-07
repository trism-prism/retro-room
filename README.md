# retro-room

A real-time retrospective board for small teams on a call: write notes privately, reveal, group, dot-vote, discuss and record action items, all live across every participant.

Built in React 19 + TypeScript + Vite, FastAPI, PostgreSQL 16 (asyncpg, raw SQL) and plain WebSockets, with no sync or CRDT libraries. The concurrency model (per-board serialized ops, commit-ordered broadcasts, DB-enforced vote budgets, per-recipient visibility) is the point of the project.

> Status: in development. See [`docs/PRD.md`](docs/PRD.md) for the spec and [`docs/EDGE_CASES.md`](docs/EDGE_CASES.md) for the concurrency contract.
