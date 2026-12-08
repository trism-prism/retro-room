# Task: v3-5 load test + write-up

**Branch:** `feat/v3-loadtest` (base `feat/v3-deploy`) · **Spec:** PRD §4.3

## Deliverables
1. `scripts/loadtest.py`: N sockets on one board across W workers, a ramped op rate, round-trip latency per op, CSV and p50/p95/p99 per step.
2. `docs/LOADTEST.md`: method, machine, charts, the ops/s per board where p99 degrades, evidence that the board row lock is the ceiling (lock waits), and what would raise it.

## Acceptance criteria
- [x] Script reproducible from the README command. Charts committed. `check.ps1 -Tier full` green. PR opened, not merged.

## Waiting on you
- Nothing blocking. Numbers are from the owner's laptop on mains power. On battery and under memory pressure, the same profile ran 4–7× slower, so rerun on mains power if you regenerate them.
