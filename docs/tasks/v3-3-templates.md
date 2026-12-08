# Task: v3-3 templates + action-item carry-over

**Branch:** `feat/v3-templates` (base `feat/v3-undo`) · **Spec:** PRD §4.3 · **Contract:** EDGE X1–X5

## Deliverables
1. Columns become board data (`boards.columns`), fixed at creation. The column CHECKs are replaced by validation against the locked board row. Old boards backfill to the default three.
2. Built-in templates (Went well/To improve/Ideas, Start/Stop/Continue, Mad/Sad/Glad, 4Ls) plus user templates (`/api/templates`).
3. Create retro with `template_id` or `columns`, and optional `carry_from`: copies not-done action items and the source's members in the same transaction.
4. Client: template picker and carry-over select on create, columns rendered from board data, a "carried from" badge.

## Acceptance criteria
- [ ] `check.ps1 -Tier full` green locally and in CI. Tests for X1–X5.
- [ ] Mutation check: removing column validation makes X1 fail.
- [ ] simulate uses a random template and passes. README updated. PR opened, not merged.

## Waiting on you
- Nothing blocking. PR is stacked on v3-2 (base `feat/v3-undo`).
