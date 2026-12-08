# Task: v3-6 UI/UX identity pass

**Branch:** `feat/v3-design` (base `main`: PRs #3–#7 were merged before this started) · Design decisions delegated to the implementer by the owner (2026-12-07).

## Deliverables
1. A visual identity: wordmark, type scale with a self-hosted font, spacing, radius and motion tokens, both themes. CSS variables only, no UI kit.
2. UX fixes: onboarding empty state, clearer phase stepper with confirmation before `closed`, timer urgency, drag affordances plus a keyboard move menu, votes-remaining dots, a facilitator present mode in Discuss, responsive down to 1024 px, focus rings, `aria-live` for remote changes.
3. A new demo GIF.

## Acceptance criteria
- [x] Screenshots of every phase in both themes in the PR (`docs/media/design/`). WCAG AA contrast in both themes (computed for every token pair; axe-core clean on every page in both themes). Lighthouse accessibility ≥ 95 on the board page (100 in write, vote and discuss).
- [x] `check.ps1 -Tier full` green. PR opened, not merged.

## Waiting on you
- **Taste guide path:** the UI blueprint (`vault/blueprints/kiln-ux-standards.md`) points to `C:/Work/Code/_shared/ux-ui-kit/taste/design-taste.md`, which doesn't exist on this machine. The pass followed the blueprint's own rules instead. Fix or drop that reference when convenient.
- **Optional, a human look at motion:** the timer pulse, note entry and drag were checked in headless Chrome screenshots and the recorded GIF, not watched live at full frame rate.
